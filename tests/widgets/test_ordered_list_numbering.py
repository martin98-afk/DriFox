"""有序列表编号注入（Servo 0.8 marker 不递增的应用层替代）。"""

from plugins.qt_frontend.widgets.card_render_core import number_ordered_lists


def test_numbers_items_and_restarts_in_nested_list():
    html = number_ordered_lists("<ol><li>一</li><li>二<ol><li>甲</li><li>乙</li></ol></li></ol>")
    assert html == (
        '<ol><li data-n="1">一</li>'
        '<li data-n="2">二<ol><li data-n="1">甲</li><li data-n="2">乙</li></ol></li></ol>'
    )


def test_unordered_list_untouched():
    html = "<ul><li>甲</li><li>乙</li></ul>"
    assert number_ordered_lists(html) == html


def test_value_attribute_resets_following_numbers():
    html = number_ordered_lists('<ol><li>一</li><li value="7">七</li><li>八</li></ol>')
    assert html == '<ol><li data-n="1">一</li><li data-n="7" value="7">七</li><li data-n="8">八</li></ol>'


def test_attributes_with_angle_brackets_do_not_truncate():
    html = number_ordered_lists('<ol><li title="a > b">一</li></ol>')
    assert html == '<ol><li data-n="1" title="a > b">一</li></ol>'


def test_without_list_items_returns_input_unchanged():
    html = "<p>纯文本 &lt;li&gt;</p>"
    assert number_ordered_lists(html) is html
