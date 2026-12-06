"""Разбор HTML в дерево для замков (FB-33 стопка 20, T1: G11, 10.7, 19-f7-locks).

Замок читает ответ вьюхи как дерево, а не регэкспом по тексту: тег, атрибуты, вложенность и
порядок в документе. Без новых зависимостей (`html.parser` из стандартной библиотеки).
"""

from __future__ import annotations

from html.parser import HTMLParser

VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)


class Node:
    def __init__(self, tag: str, attrs: dict[str, str | None], pos: int, parent: Node | None):
        self.tag = tag
        self.attrs = attrs
        self.pos = pos  # порядковый номер открытия в документе — сравнение «раньше/позже»
        self.parent = parent
        self.children: list[Node | str] = []

    @property
    def text(self) -> str:
        """Весь видимый и скрытый текст внутри узла, пробелы схлопнуты."""
        parts = [c if isinstance(c, str) else c.text for c in self.children]
        return " ".join("".join(parts).split())

    def has_class(self, name: str) -> bool:
        return name in (self.attrs.get("class") or "").split()

    def walk(self):
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.walk()

    def find_all(self, tag: str | None = None, **attrs) -> list[Node]:
        """Потомки с тегом `tag` и атрибутами: `name="x"` — равно, `name=True` — есть."""
        out = []
        for node in self.walk():
            if tag and node.tag != tag:
                continue
            if all(
                (key.replace("_", "-") in node.attrs)
                if want is True
                else node.attrs.get(key.replace("_", "-")) == want
                for key, want in attrs.items()
            ):
                out.append(node)
        return out

    def find(self, tag: str | None = None, **attrs) -> Node | None:
        found = self.find_all(tag, **attrs)
        return found[0] if found else None

    def ancestors(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, 0, None)
        self._cur = self.root
        self._n = 0

    def handle_starttag(self, tag, attrs):
        # браузер вложенную <form> выбрасывает молча — дерево замка тогда лгало бы о вложенности
        if tag == "form" and any(n.tag == "form" for n in (self._cur, *self._cur.ancestors())):
            raise AssertionError("вложенная форма")
        self._n += 1
        node = Node(tag, dict(attrs), self._n, self._cur)
        self._cur.children.append(node)
        if tag not in VOID:
            self._cur = node

    def handle_startendtag(self, tag, attrs):
        self._n += 1
        self._cur.children.append(Node(tag, dict(attrs), self._n, self._cur))

    def handle_endtag(self, tag):
        node = self._cur
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self._cur = node.parent

    def handle_data(self, data):
        self._cur.children.append(data)


def parse(html: str) -> Node:
    builder = _Builder()
    builder.feed(html)
    builder.close()
    return builder.root
