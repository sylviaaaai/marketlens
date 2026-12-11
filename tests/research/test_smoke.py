"""Synthetic HTTP fixtures used by the formal collection tests."""
from marketlens.adapters.xiaohongshu_mcp import Response, utc_now

def response(payload, endpoint="/api/v1/feeds/search", status=200, error=None):
    now = utc_now()
    return Response(endpoint, "POST", now, now, 12, status, payload, error)


def detail(source_id):
    return {"success": True, "data": {"feed_id": source_id, "data": {
        "note": {"noteId": source_id, "type": "normal", "xsecToken": "synthetic_access_secret",
                 "interactInfo": {"likedCount": "1.2万", "commentCount": "100+", "sharedCount": "0"},
                 "time": "yesterday", "imageList": [{"width": 100, "urlDefault": "https://example.invalid/demo.jpg"}]},
        "comments": {"hasMore": True, "list": [
            {"id": "synthetic_parent", "content": "synthetic_demo", "likeCount": "0",
             "subComments": [{"id": "synthetic_reply", "content": "synthetic_demo", "createTime": 1702195200000}]},
            {"content": "synthetic_demo anonymous", "subComments": [{"content": "synthetic_demo anonymous reply"}]}]}}}}
