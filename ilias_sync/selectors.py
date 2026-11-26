"""Central selector catalog.

Only standards-based diagnostic, authentication and link selectors live here.
Mannheim-specific object recognition is based on inspected URL semantics; no
installation-specific CSS class is guessed.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SelectorCatalog:
    visible_links: str = "a[href]"
    password_input: str = 'input[type="password"]'
    auth_action_candidates: str = 'a, button, input[type="submit"], input[type="button"]'


SELECTORS = SelectorCatalog()
