"""Keep exact observed identity text distinct from predicates around it."""

import re


def inside_product_name(text: str, start: int, end: int, names: tuple[str, ...]) -> bool:
    return any(match.start() <= start and end <= match.end()
               for name in names if name for match in re.finditer(re.escape(name), text))


def product_alias_indices(alias: str, names: tuple[str, ...]) -> set[int]:
    """Resolve an explicit full name or suffix noun to all matching identities.

    A suffix such as a category name remains ambiguous when several observed
    names share it. A trailing parenthesized qualifier may be omitted from a
    short name; the complete original public name remains an identity too.
    Unknown names and one-character fragments supply no proof.
    """
    if len(alias) < 2:
        return set()
    return {index for index, name in enumerate(names)
            if name == alias or re.sub(
                r'(?:\([^()]+\)|\uff08[^\uff08\uff09]+\uff09)$', '', name,
            ).rstrip().endswith(alias)}
