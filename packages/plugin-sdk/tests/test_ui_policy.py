import base64
import hashlib

import pytest
from ohmymeme_plugin_sdk.ui_policy import validate_ui_html


def test_style_hash_matches_exact_response_bytes():
    style = "\r\n.文字 { color: red; }\r\n".encode()
    content = b"<!-- <style>not active</style> -->\r\n<style>" + style + b"</style>"
    expected = base64.b64encode(hashlib.sha256(style).digest()).decode()
    assert validate_ui_html(content) == ("'sha256-" + expected + "'",)


@pytest.mark.parametrize(
    "content",
    [
        b"<script>run()</script>",
        b"<button ONCLICK='run()'>Run</button>",
        b"<script src='ui.js'>run()</script>",
        b"<script src='ui.js'/>",
        b"<style>unclosed",
        b'<script type="application/json">{"unclosed":true}',
        b"<p style='display:none'>hidden</p>",
    ],
)
def test_rejects_content_incompatible_with_host_csp(content):
    with pytest.raises(ValueError, match="ui_"):
        validate_ui_html(content)


def test_external_script_and_json_data_do_not_require_inline_execution():
    assert (
        validate_ui_html(
            b'<script src="ui.js"></script>'
            b'<script type="application/json">{"a":1}</script>'
        )
        == ()
    )
