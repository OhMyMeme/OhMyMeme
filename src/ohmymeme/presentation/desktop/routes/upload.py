"""上传路由的有界请求体读取。"""

import base64
import binascii
import json
import logging

from ohmymeme.domain.imports import ImportBytes

logger = logging.getLogger(__name__)

UPLOAD_BODY_LIMIT = 28 * 1024 * 1024


def read_upload_body(stream):
    """读取不超过本地上传限制的请求体。"""
    body = stream.read(UPLOAD_BODY_LIMIT + 1)
    if len(body) > UPLOAD_BODY_LIMIT:
        return None
    return body


def register_upload_routes(owner, app, bottle):
    # 只装配路由，导入仍交给 Container 的同一图片服务
    @app.route("/api/upload/", method="POST")
    def upload_memes():
        # 保持 JSON/列表/base64 校验及原有状态码，不改变导入策略
        try:
            content_length = bottle.request.headers.get("Content-Length", "0")
            if content_length.isdigit() and int(content_length) > UPLOAD_BODY_LIMIT:
                bottle.response.status = 413
                return {"ok": False, "error": "上传内容超过限制"}
            body = read_upload_body(bottle.request.body)
            if body is None:
                bottle.response.status = 413
                return {"ok": False, "error": "上传内容超过限制"}
            data = json.loads(body)
            files = data.get("files", []) if isinstance(data, dict) else data
            if not isinstance(files, list) or len(files) > 200:
                bottle.response.status = 413
                return {"ok": False, "error": "上传项目超过限制"}
            requests = []
            for item in files:
                oname = item.get("name", "")
                b64 = item.get("data", "")
                if not oname or not b64:
                    continue
                if len(b64) > UPLOAD_BODY_LIMIT:
                    continue
                try:
                    raw = base64.b64decode(b64, validate=True)
                except (ValueError, binascii.Error):
                    bottle.response.status = 400
                    return {"ok": False, "error": "文件数据解码失败"}
                requests.append(ImportBytes(raw, oname))
            if requests:
                result = owner._container.create_import_service(
                    owner._decode_stego
                ).import_batch(requests)
                if result.rejected:
                    bottle.response.status = 400
                    return {"ok": False, "error": "图片解析失败或超过导入限制"}
            return {"ok": True}
        except Exception as error:
            logger.error("upload error: %s", error)
            bottle.response.status = 500
            return {"ok": False, "error": str(error)}
