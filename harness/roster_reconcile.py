"""Reconcile a private roster from explicitly declared additions and removals."""

from __future__ import annotations

import re
import tomllib


def reconcile(text: str, remove: set[str], add: set[str]) -> str:
    """Preserve user fields; migrate legacy keys and remove departed identities."""
    if remove & add:
        raise ValueError("additions and removals overlap")
    if any(not re.fullmatch(r"[A-Za-z0-9._+-]+@gsa\.gov", e) for e in remove | add):
        raise ValueError("expected explicitly declared GSA email identities")
    data = tomllib.loads(text)
    # Legacy empty inline-table placeholders are not actual membership lists.
    groups = data.get("groups", {})
    if any(not isinstance(g, list) for g in groups.values()):
        raise ValueError("unsupported legacy group structure")
    for members in groups.values():
        if any(not isinstance(m, str) and m != {} for m in members):
            raise ValueError("unsupported group member structure")
    if data.get("teams"):
        raise ValueError("team reconciliation requires an explicit separate review")
    header = ["[groups]"]
    for key, members in groups.items():
        import json

        kept = [m for m in members if isinstance(m, str) and m not in remove]
        if kept:
            header.extend(
                [f"[groups.{json.dumps(key)}]", f"members = {json.dumps(kept)}"]
            )
    blocks = re.split(r"(?m)(?=^\[)", text)
    retained = []
    for block in blocks:
        if not block.startswith('[users."'):
            continue
        match = re.match(r'\[users\."([^"\n]+)"\]', block)
        if not match:
            raise ValueError("unsupported user table syntax")
        if match[1] not in remove:
            retained.append(re.sub(r"(?m)^helix(\s*=)", r"ghe\1", block).rstrip())
    for email in sorted(add - data.get("users", {}).keys()):
        retained.append(f'[users."{email}"]\ngh = ""\nghe = ""\ngitlab = ""')
    result = "\n".join(header) + "\n\n" + "\n\n".join(retained) + "\n"
    updated = tomllib.loads(result)
    expected = (data.get("users", {}).keys() - remove) | add
    if set(updated["users"]) != expected:
        raise ValueError("roster identity reconciliation failed")
    return result
