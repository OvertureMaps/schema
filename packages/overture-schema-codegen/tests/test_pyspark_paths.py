"""Tests for the path strings that model-constraint descriptors carry."""

import pytest

from overture.schema.codegen.pyspark._paths import join_path, path_names


class TestJoinPath:
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (("a",), "a"),
            (("a", "b"), "a.b"),
            (("parent", "child", "leaf"), "parent.child.leaf"),
            (("@spider",), "@spider"),
            (("addr:country",), "addr:country"),
            ((), ""),
        ],
    )
    def test_ordinary_names_are_joined_with_dots(
        self, names: tuple[str, ...], expected: str
    ) -> None:
        assert join_path(*names) == expected

    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            (("a.b",), "`a.b`"),
            (("a.b", "c"), "`a.b`.c"),
            (("p", "a.b"), "p.`a.b`"),
            (("a`b",), "`a``b`"),
            (("a[]",), "`a[]`"),
            (("a{key}",), "`a{key}`"),
        ],
    )
    def test_a_name_that_is_path_syntax_is_quoted(
        self, names: tuple[str, ...], expected: str
    ) -> None:
        assert join_path(*names) == expected

    @pytest.mark.parametrize("name", ['a"b', "a\\b", "a b", "caf\u00e9"])
    def test_quotes_and_backslashes_are_not_path_syntax(self, name: str) -> None:
        assert join_path(name) == name


class TestPathNames:
    @pytest.mark.parametrize(
        "names",
        [
            ("a",),
            ("a", "b"),
            ("a.b",),
            ("a.b", "c.d"),
            ("a`b", "c``d"),
            ('a"b', "a\\b"),
            ("a[]", "b{key}"),
            ("x\u00b2", "\ufb01x"),
        ],
    )
    def test_names_survive_a_round_trip(self, names: tuple[str, ...]) -> None:
        assert path_names(join_path(*names)) == names

    def test_empty_path_has_no_names(self) -> None:
        assert path_names("") == ()

    def test_a_lone_star_is_quoted(self) -> None:
        """Spark reads a bare `F.col("*")` as every column."""
        assert join_path("*") == "`*`"
        assert path_names("`*`") == ("*",)

    def test_an_empty_name_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="empty field name"):
            join_path("a", "")

    def test_a_dotted_path_is_split_into_segments(self) -> None:
        assert path_names("struct.leaf") == ("struct", "leaf")
