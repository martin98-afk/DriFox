"""文件增量筛选保持全量评分顺序，不影响插件与会话的即时结果。"""

from app.widgets.cards.floating.file_mention_card import FileMentionCard


def _items(*names):
    return [dict(name=name, relative_path=f"src/{name}", path=f"/src/{name}", type="file") for name in names]


def test_narrow_in_original_order_across_fuzzy_threshold(qtbot, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    files = card._file_cache = _items("ab-xcd", "abcd", "a-b-c-d", "xxabcd", "other", "x", "y")
    visits = []
    score = card._score_item

    def counted(item, query, fuzzy=None):
        visits.append(item)
        return score(item, query, fuzzy)

    monkeypatch.setattr(card, "_score_item", counted)
    for term in ("a", "ab", "abc", "abcd", "abcd", "ab", "src"):
        previous = len(visits)
        ranked = sorted(files, key=lambda item: -score(item, term))
        assert card._search_files(term) == [item for item in ranked if score(item, term)]
        if term == "abc":
            assert len(visits) - previous == len(files)
        elif term == "abcd":
            assert len(visits) - previous <= 4
    before = len(visits)
    assert card._search_files("src") == files
    assert len(visits) == before


def test_boolean_expansion_and_file_changes(qtbot):
    card = FileMentionCard()
    qtbot.addWidget(card)
    one, two, three = _items("first.py", "second.py", "hello.txt")
    card._file_cache = [one, two, three]
    for query, expected in (
        ("py&f", [one]),
        ("py&fi", [one]),
        ("py&fi|", [one]),
        ("py&fi|&\t&", [one]),
        ("py&fi|&\t&txt", [one, three]),
        ("py&fi|txt", [one, three]),
        ("py&fi|txt&s", [one, three]),
        ("py&fi|txt&se", [one]),
        ("py", [one, two]),
    ):
        assert card._search_files(query) == expected
    card._file_cache = [two, three, one]
    assert card._search_files("py") == [two, one]
    card._sort_file_cache()
    assert card._search_files("py") == [one, two]
    card._file_cache.append(_items("new.py")[0])
    assert len(card._search_files("py")) == 3


def test_same_query_updates_non_file_sections(qtbot):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card._file_cache = _items("hello.md")
    card._collect_session_items = lambda: []
    card._collect_mention_items = lambda: []
    card.load_items("hello")
    card._collect_session_items = lambda: [
        dict(type="session", name="Hello again", path="session://1", relative_path="Hello again")
    ]
    card.load_items("hello")
    assert card._filtered_items[-1]["name"] == "Hello again"


def test_large_fuzzy_search_matches_literal_subsequence(qtbot):
    card = FileMentionCard()
    qtbot.addWidget(card)
    terms = ["a..a", "m[1]", "f+*i", "迷你模型", "ab_cd", "ab^$", "a\\-b", "abc?", "r(1)", "s #c"]
    files = card._file_cache = _items(*(prefix + "-".join(q) + ".txt" for prefix in ("", "a", "z") for q in terms))
    files.extend(_items(*(f"file-{i}.py" for i in range(300))))
    for term in terms:

        def score(item):
            return card._score_item(item, term)

        expected = [item for item in sorted(files, key=score, reverse=True) if score(item)]
        assert card._search_files(term) == expected
