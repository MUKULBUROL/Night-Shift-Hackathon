"""Safe XML parser rejecting DTD, entity expansion, and external entities."""

from __future__ import annotations

from dataclasses import dataclass, field
from xml.parsers import expat

from packages.domain.errors import PolicyBlockedError, ValidationDomainError
from packages.github_integration.safety import MAX_FILE_READ_BYTES


@dataclass(frozen=True)
class XmlNode:
    """Immutable namespace-stripped XML element representation."""

    tag: str
    attrib: dict[str, str] = field(default_factory=dict)
    text: str = ""
    children: tuple[XmlNode, ...] = ()

    def find_child(self, tag: str) -> XmlNode | None:
        """Return first direct child matching tag."""
        for child in self.children:
            if child.tag == tag:
                return child
        return None

    def find_children(self, tag: str) -> list[XmlNode]:
        """Return all direct children matching tag."""
        return [child for child in self.children if child.tag == tag]

    def child_text(self, tag: str) -> str | None:
        """Return trimmed text of the first matching direct child, or None if missing/empty."""
        child = self.find_child(tag)
        if child is None:
            return None
        value = child.text.strip()
        return value or None

    def iter_descendants(self, tag: str | None = None) -> list[XmlNode]:
        """Return descendants (depth-first), optionally filtered by tag."""
        matches: list[XmlNode] = []
        for child in self.children:
            if tag is None or child.tag == tag:
                matches.append(child)
            matches.extend(child.iter_descendants(tag))
        return matches


def _strip_ns(raw_tag: str) -> str:
    return raw_tag.rsplit("|", 1)[-1]


def parse_safe_xml(
    raw_xml: str,
    *,
    max_bytes: int = MAX_FILE_READ_BYTES,
    allow_jacoco_doctype: bool = False,
) -> XmlNode:
    """Parse untrusted XML using Expat while blocking all DTD and entity constructs."""
    encoded = raw_xml.encode("utf-8")
    if len(encoded) > max_bytes:
        raise PolicyBlockedError(
            "XML document exceeds maximum safe inspection size.",
            details={"size": len(encoded), "max_bytes": max_bytes},
        )

    parser = expat.ParserCreate("UTF-8", "|")
    stack: list[tuple[str, dict[str, str], list[str], list[XmlNode]]] = []
    root_node: XmlNode | None = None

    def _reject_dtd(*_args: object, **_kwargs: object) -> None:
        raise PolicyBlockedError("DTD and entity declarations are prohibited in untrusted XML.")

    def _check_doctype(
        doctype_name: str,
        sysid: str | None,
        pubid: str | None,
        has_internal_subset: int,
    ) -> None:
        if (
            allow_jacoco_doctype
            and doctype_name == "report"
            and (pubid or "").startswith("-//JACOCO//DTD Report ")
            and (sysid or "") == "report.dtd"
            and not has_internal_subset
        ):
            return
        raise PolicyBlockedError("DTD and entity declarations are prohibited in untrusted XML.")

    def _reject_external_entity(*_args: object, **_kwargs: object) -> int:
        raise PolicyBlockedError("External XML entity references are prohibited.")

    def _start_element(name: str, attrs: dict[str, str]) -> None:
        clean_attrs = {_strip_ns(k): v for k, v in attrs.items()}
        stack.append((_strip_ns(name), clean_attrs, [], []))

    def _char_data(data: str) -> None:
        if stack:
            stack[-1][2].append(data)

    def _end_element(_name: str) -> None:
        nonlocal root_node
        tag, attrs, text_parts, children = stack.pop()
        node = XmlNode(
            tag=tag,
            attrib=attrs,
            text="".join(text_parts).strip(),
            children=tuple(children),
        )
        if stack:
            stack[-1][3].append(node)
        else:
            root_node = node

    parser.StartDoctypeDeclHandler = _check_doctype
    parser.EntityDeclHandler = _reject_dtd
    parser.UnparsedEntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = _reject_external_entity
    parser.StartElementHandler = _start_element
    parser.CharacterDataHandler = _char_data
    parser.EndElementHandler = _end_element

    try:
        parser.Parse(encoded, True)
    except expat.ExpatError as exc:
        raise ValidationDomainError(
            f"Malformed XML document: {expat.ErrorString(exc.code)}"
        ) from exc

    if root_node is None:
        raise ValidationDomainError("XML document is empty.")
    return root_node
