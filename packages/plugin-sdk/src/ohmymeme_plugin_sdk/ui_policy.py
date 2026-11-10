import base64
import hashlib
from html.parser import HTMLParser


class _UiParser(HTMLParser):
    # 只校验 CSP 所需的静态约束，不尝试重写或净化插件 HTML。
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        self.lines = [0] + [
            index + 1 for index, char in enumerate(text) if char == "\n"
        ]
        self.style_start = None
        self.script = False
        self.executable_script = False
        self.hashes = []

    # 源位置按字符切片后重新编码，保留真正发送的 UTF-8 样式字节。
    def _source_position(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if any(name.startswith("on") for name, _ in attrs):
            raise ValueError("ui_inline_event_forbidden")
        if any(name == "style" and value for name, value in attrs):
            raise ValueError("ui_inline_style_attribute_forbidden")
        if tag == "script":
            values = dict(attrs)
            self.script = True
            if values.get("type", "").lower().strip() not in (
                "application/json",
                "application/ld+json",
            ):
                if not values.get("src", "").strip():
                    raise ValueError("ui_inline_script_forbidden")
                self.executable_script = True
        elif tag == "style":
            self.style_start = self._source_position() + len(self.get_starttag_text())

    def handle_data(self, data):
        if self.executable_script and data.strip():
            raise ValueError("ui_inline_script_forbidden")

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = False
            self.executable_script = False
        elif tag == "style" and self.style_start is not None:
            content = self.text[self.style_start : self._source_position()].encode(
                "utf-8"
            )
            digest = base64.b64encode(hashlib.sha256(content).digest()).decode("ascii")
            self.hashes.append("'sha256-" + digest + "'")
            self.style_start = None

    def handle_startendtag(self, tag, attrs):
        if tag in ("script", "style"):
            raise ValueError("ui_invalid_raw_text_element")
        self.handle_starttag(tag, attrs)


def validate_ui_html(content: bytes) -> tuple[str, ...]:
    """校验外置脚本与事件属性，返回内联样式的 CSP 摘要。"""
    parser = _UiParser(content.decode("utf-8"))
    parser.feed(parser.text)
    parser.close()
    if parser.style_start is not None or parser.script:
        raise ValueError("ui_unclosed_raw_text_element")
    return tuple(dict.fromkeys(parser.hashes))
