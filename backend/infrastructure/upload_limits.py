from fastapi.responses import JSONResponse


class UploadTooLarge(Exception):
    pass


class UploadSizeLimit:
    def __init__(self, app, limit):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") not in ("/api/knowledge/import-file", "/api/knowledge/import-markdown"):
            await self.app(scope, receive, send)
            return
        received = 0
        exceeded = False
        rejected = False

        async def limited_receive():
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.limit:
                    exceeded = True
                    raise UploadTooLarge()
            return message

        async def reject():
            nonlocal rejected
            if not rejected:
                rejected = True
                response = JSONResponse({"message": "上传请求超过 100 MB 文件及表单限制。", "code": "PAYLOAD_TOO_LARGE"}, 413)
                await response(scope, receive, send)

        async def limited_send(message):
            if exceeded:
                await reject()
            else:
                await send(message)

        try:
            await self.app(scope, limited_receive, limited_send)
        except UploadTooLarge:
            await reject()
