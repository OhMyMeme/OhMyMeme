from ohmymeme.core.domain.collation import natural_key


def test_natural_key_orders_digit_segments_as_integers():
    # Given: 数字段名称
    # When: 按自然排序键排序
    # Then: 1 < 2 < 10 而不是字典序
    assert sorted(["a10", "a2", "a1"], key=natural_key) == ["a1", "a2", "a10"]


def test_natural_key_is_case_insensitive_for_text_segments():
    # Given: 仅大小写不同的名称
    # When: 生成排序键
    # Then: 文本段统一小写
    assert natural_key("Alpha2") == natural_key("alpha2")


def test_natural_key_falls_back_to_code_points_without_pinyin():
    # Given: 未注入拼音的中文名称
    # When: 生成排序键
    # Then: 按原码点比较（"波" U+6CE2 小于 "阿" U+963F）
    assert natural_key("波") < natural_key("阿")
    assert natural_key("阿") == ((1, "阿"),)


def test_natural_key_uses_injected_pinyin_provider():
    # Given: 调用方注入的拼音映射
    # When: 生成排序键
    # Then: 文本段按拼音转换，排序结果与码点顺序相反
    def fake_pinyin(text):
        return {"阿": ["a"], "波": ["b"]}.get(text, [text])

    assert natural_key("阿", fake_pinyin) == ((1, "a"),)
    assert natural_key("阿", fake_pinyin) < natural_key("波", fake_pinyin)


def test_natural_key_keeps_digit_and_text_segments_apart():
    # Given: 数字与文本混合的名称
    # When: 生成排序键
    # Then: 数字段排在文本段之前且保留各自内容
    assert natural_key("2组") == ((0, 2), (1, "组"))
