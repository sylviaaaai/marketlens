"""Paid-call write-ahead ledger and conservative reservations over existing Provider.

An interrupted/timeout request may have been billed. Without provider idempotency,
exactly-once cannot be promised: such requests block for reconciliation, not retry.
"""
import json
from pathlib import Path
from time import perf_counter,sleep
from experiments.product_identity_kb.storage import digest
from marketlens.annotation.ai import provider
from .dataset import upper_tokens,price
from .store import dump,read,now


class BudgetStop(ValueError):pass
class UncertainRequest(ValueError):pass
class NetworkCircuitOpen(UncertainRequest):pass
class PauseRequested(ValueError):pass
class RejectedRequest(ValueError):pass


class Broker:
    def __init__(self,store,rid,pid,cfg,scope,stage,key,transport=None):
        self.store=store;self.rid=rid;self.pid=pid;self.cfg=cfg;self.scope=scope;self.stage=stage
        self.key=key;self.transport=transport or provider._request

    def identity(self,model,messages,params):return digest([self.stage,self.scope,model,messages,params])

    def _recover_receipt(self,c,row,model):
        path=self.store.root/'responses'/(row['id']+'.json')
        if row['state']!='started' or not path.is_file():return row
        try:
            from openai.types.chat import ChatCompletion
            payload=ChatCompletion.model_validate(read(path));usage=payload.usage
        except (ValueError,OSError):return row
        exact=usage is not None
        cost=price(model['model_id'],usage.prompt_tokens,usage.completion_tokens,self.cfg['pricing']) if exact else row['reserved']
        c.execute("UPDATE calls SET state='completed',response=?,cost=?,input_tokens=?,output_tokens=?,usage_estimated=? WHERE id=?",
            (str(path),cost,usage.prompt_tokens if exact else None,usage.completion_tokens if exact else None,not exact,row['id']))
        self.store.event(c,self.rid,'recovered_saved_api_receipt',dict(request_id=row['id']))
        return c.execute('SELECT * FROM calls WHERE id=?',(row['id'],)).fetchone()

    def check(self,model,messages,params):
        ident=self.identity(model,messages,params); upper=upper_tokens(messages)
        if self.stage=='identity' and upper>24000:raise ValueError('identity_context_exceeds_budgeted_ceiling')
        reserve=price(model['model_id'],upper,params['max_tokens'],self.cfg['pricing'])
        with self.store.db() as c:
            cached=c.execute('SELECT * FROM calls WHERE id=?',(ident,)).fetchone()
            if cached:
                cached=self._recover_receipt(c,cached,model)
                if cached['state']=='completed':return ident,reserve,dict(cached)
                if cached['state']=='started':raise UncertainRequest('paid_request_outcome_unknown_manual_reconciliation_required')
                if cached['error']=='HTTP_429':raise RejectedRequest('request_definitely_rejected')
                raise ValueError('provider_request_rejected_'+str(cached['error']))
            self._limits(c,reserve)
        return ident,reserve,None

    def _limits(self,c,reserve):
        if self.cfg.get('credential_mode')=='session' and self.key=='offline-no-api':
            raise BudgetStop('session_api_key_required')
        run=c.execute('SELECT * FROM runs WHERE id=?',(self.rid,)).fetchone()
        if run['pause']:raise PauseRequested('pause_requested')
        approval=c.execute('SELECT * FROM approvals WHERE run_id=?',(self.rid,)).fetchone()
        manifest=read(run['manifest'])
        if not approval or approval['fingerprint']!=manifest['fingerprint'] or approval['ceiling']!=self.cfg['budget_cny']:
            raise BudgetStop('budget_not_authorized')
        account=c.execute('SELECT * FROM budget_accounts WHERE id=?',(self.cfg['budget_scope'],)).fetchone()
        spent=c.execute("SELECT coalesce(sum(coalesce(c.cost,c.reserved)),0) FROM calls c JOIN runs r ON r.id=c.run_id WHERE json_extract(r.config,'$.budget_scope')=?",(self.cfg['budget_scope'],)).fetchone()[0]
        if not account or spent+reserve>min(account['ceiling'],approval['ceiling'])+1e-10:raise BudgetStop('budget_exhausted_before_request')
        if self.stage=='identity' and c.execute("SELECT count(*) FROM calls c JOIN runs r ON r.id=c.run_id WHERE json_extract(r.config,'$.budget_scope')=? AND c.stage='identity'",(self.cfg['budget_scope'],)).fetchone()[0]>=self.cfg['identity_max_calls']:
            raise BudgetStop('identity_call_limit_reached')

    def __call__(self,model,key,kind,messages,params,client_factory):
        self.last_request_id=self.identity(model,messages,params)
        ident,reserve,cached=self.check(model,messages,params)
        if cached:
            from openai.types.chat import ChatCompletion
            return ChatCompletion.model_validate(read(cached['response']))
        if self.key in json.dumps(messages,ensure_ascii=False):raise ValueError('credential_in_model_input')
        # UNIQUE request identity protects even separate workers/runs from racing.
        with self.store.db() as c:
            row=c.execute('SELECT * FROM calls WHERE id=?',(ident,)).fetchone()
            if row:raise UncertainRequest('concurrent_request_already_reserved')
            self._limits(c,reserve)
            c.execute('INSERT INTO calls(id,run_id,post_id,stage,state,reserved,created) VALUES(?,?,?,?,?,?,?)',
                (ident,self.rid,self.pid,self.stage,'started',reserve,now()))
            self.store.event(c,self.rid,'request_reserved',dict(request_id=ident,stage=self.stage,reserved_cny=reserve))
        started=perf_counter()
        try:
            response=self.transport(model,key,kind,messages,params,client_factory)
            payload=response.model_dump(mode='json')
            if self.key in json.dumps(payload,ensure_ascii=False):raise UncertainRequest('credential_echo_not_saved')
            path=self.store.root/'responses'/(ident+'.json');dump(path,payload)
            usage=payload.get('usage') or {};pi=usage.get('prompt_tokens');po=usage.get('completion_tokens')
            exact=type(pi) is int and type(po) is int
            cost=price(model['model_id'],pi,po,self.cfg['pricing']) if exact else reserve
            with self.store.db() as c:
                c.execute("UPDATE calls SET state='completed',cost=?,input_tokens=?,output_tokens=?,usage_estimated=?,response=? WHERE id=?",
                    (cost,pi,po,not exact,str(path),ident))
                self.store.event(c,self.rid,'request_completed',dict(request_id=ident,actual_model=payload.get('model'),seconds=perf_counter()-started,usage=usage,list_cost_estimate=cost))
            if cost>reserve+1e-9:raise BudgetStop('billing_exceeded_conservative_reservation_stop_and_review')
            return response
        except BaseException as error:
            # Error strings/headers may contain credentials. Persist only safe type/status.
            code=getattr(error,'status_code',None)
            with self.store.db() as c:
                if code in (400,401,403,404,422,429):
                    c.execute("UPDATE calls SET state='rejected',cost=0,error=? WHERE id=?",('HTTP_'+str(code),ident))
                else:
                    c.execute('UPDATE calls SET error=? WHERE id=?',(type(error).__name__,ident))
                state=c.execute('SELECT state FROM calls WHERE id=?',(ident,)).fetchone()[0]
            if state=='started' and isinstance(error,Exception):
                diagnostic=provider.failure_metadata(error)
                blocked=any(x.get('winerror')==10013 or (x['type']=='PermissionError' and x.get('errno')==13)
                            for x in diagnostic['exception_chain'])
                with self.store.db() as c:
                    self.store.event(c,self.rid,'request_transport_failed',dict(request_id=ident,**diagnostic))
                    recent=c.execute('SELECT state,error FROM calls WHERE run_id=? ORDER BY rowid DESC LIMIT 3',(self.rid,)).fetchall()
                disconnected=len(recent)==3 and all(r['state']=='started' and r['error'] in
                    ('APIConnectionError','APITimeoutError','TimeoutError','ConnectionError') for r in recent)
                if blocked or disconnected:
                    # Signal other extraction producers immediately, before the
                    # rate-limit sleep or the serial consumer observes this future.
                    with self.store.db() as c:
                        c.execute('UPDATE runs SET pause=1 WHERE id=?',(self.rid,))
                    raise NetworkCircuitOpen('local_network_permission_denied_batch_paused' if blocked
                                             else 'consecutive_connection_failures_batch_paused') from None
                raise UncertainRequest('paid_request_outcome_unknown_manual_reconciliation_required') from None
            raise
        finally:sleep(self.cfg['request_interval'])
