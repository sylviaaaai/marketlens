"""Bounded extraction producers and one KB consumer; no second task owner."""
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from threading import BoundedSemaphore
from .store import dump
from .aggregate import load_item,adapt_item
from .transport import BudgetStop,PauseRequested,UncertainRequest,NetworkCircuitOpen


def run_posts(store,rid,kb,cfg,key,lookup,folder,snapshots,transport,stop_after,max_posts):
    from .runner import _extract,_identity,retry_token,safe_error
    from marketlens.annotation.ai import provider
    semaphore=BoundedSemaphore(2);request=transport or provider._request
    def bounded(*args):
        with semaphore:return request(*args)
    jobs=[j for j in store.jobs(rid) if j['state'] in ('pending','retryable')]
    if max_posts is not None:jobs=[j for j in jobs if j['state']=='pending'][:max_posts]
    queue=iter(jobs);futures={};exhausted=False;halt=None;error_code=None
    def snapshot_due():
        count=store.counts(rid)['states'].get('completed',0)
        return snapshots.clock()>=snapshots.retry_after and count>snapshots.last_count and (count-snapshots.last_count>=snapshots.posts or
                                               snapshots.clock()-snapshots.last_time>=snapshots.seconds)
    def fill(pool,held=0):
        nonlocal exhausted,halt
        if store.run(rid)['pause']:halt=halt or 'paused'
        if snapshot_due():return
        while not exhausted and not halt and len(futures)<2:
            done=store.counts(rid)['states'].get('completed',0)
            if stop_after is not None and done+len(futures)+held>=stop_after:return
            try:job=next(queue)
            except StopIteration:exhausted=True;return
            pid=job['post_id']
            with store.db() as c:unknown=c.execute("SELECT 1 FROM calls WHERE run_id=? AND post_id=? AND state='started'",(rid,pid)).fetchone()
            if unknown and not retry_token(store,rid,pid):
                with store.db() as c:c.execute("UPDATE jobs SET state='failed_uncertain',error='paid_request_outcome_unknown_manual_reconciliation_required' WHERE run_id=? AND post_id=?",(rid,pid))
                continue
            with store.db() as c:
                c.execute("UPDATE jobs SET state='running',attempts=attempts+1,error=NULL WHERE run_id=? AND post_id=?",(rid,pid))
                store.event(c,rid,'parallel_post_dispatched',dict(post_id=pid))
            futures[pool.submit(_extract,store,rid,lookup[pid],cfg,key,bounded)]=job
    with store.db() as c:store.event(c,rid,'parallel_execution',dict(workers=2,max_posts=max_posts,stop_after=stop_after))
    with ThreadPoolExecutor(max_workers=2,thread_name_prefix='qwen-extraction') as pool:
        snapshots.maybe_update()
        fill(pool)
        while futures:
            ready,_=wait(futures,return_when=FIRST_COMPLETED)
            # Never discard a completed response when another request asks to stop.
            for future in sorted(ready,key=lambda f:f.exception() is None):
                job=futures.pop(future);pid=job['post_id']
                try:
                    path,route=future.result()
                    # Refill before the serial consumer works. Queued results are
                    # bounded by two futures plus this one in the consumer.
                    fill(pool,held=1)
                    item=load_item(path,pid,cfg['search_category'],formal=cfg.get('run_profile')=='formal');a=adapt_item(kb,item)
                    routes=_identity(store,rid,pid,kb,cfg,key,a,bounded)
                    dump(folder/'identity_routes'/(pid+'.json'),routes)
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='completed',result=?,error=NULL WHERE run_id=? AND post_id=?",(str(path),rid,pid))
                        store.event(c,rid,'post_completed',dict(post_id=pid,extraction_route=route))
                except (BudgetStop,PauseRequested,UncertainRequest) as error:
                    uncertain=isinstance(error,UncertainRequest)
                    state='failed_uncertain' if uncertain else 'retryable'
                    with store.db() as c:
                        c.execute('UPDATE jobs SET state=?,error=? WHERE run_id=? AND post_id=?',(state,str(error),rid,pid))
                        store.event(c,rid,'post_held_uncertain' if uncertain else 'post_deferred',dict(post_id=pid,error=str(error)))
                    if isinstance(error,(BudgetStop,PauseRequested,NetworkCircuitOpen)):
                        halt=halt or ('budget_paused' if isinstance(error,BudgetStop) else 'paused');error_code=error_code or str(error)
                        with store.db() as c:c.execute('UPDATE runs SET pause=1 WHERE id=?',(rid,))
                except Exception as error:
                    with store.db() as c:
                        c.execute("UPDATE jobs SET state='failed',error=? WHERE run_id=? AND post_id=?",(safe_error(error,key),rid,pid))
                        store.event(c,rid,'post_failed',dict(post_id=pid,error=safe_error(error,key)))
                fill(pool)
            # Do not block active HTTP requests behind a heavy snapshot. At a
            # drain boundary one consumer alone may generate the publication.
            if not futures and not halt:
                snapshots.maybe_update();fill(pool)
    if halt:return halt,error_code
    remaining=any(j['state'] in ('pending','retryable','running') for j in store.jobs(rid))
    if remaining:return 'checkpoint_ready',None
    return ('completed' if all(j['state']=='completed' for j in store.jobs(rid)) else 'completed_with_failures'),None
