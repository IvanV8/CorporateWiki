ROLES = {"viewer", "editor", "admin"}
PERMISSIONS = {
    "document.read": frozenset(ROLES),
    "document.write": frozenset({"editor", "admin"}),
    "document.delete": frozenset({"admin"}),
    "space.manage": frozenset({"admin"}),
    "chat.ask": frozenset(ROLES),
    "audit.read": frozenset({"admin"}),
    "index.admin": frozenset({"admin"}),
}


def decide(roles: list[str], spaces: list[str], action: str, resource: dict) -> tuple[bool, str]:
    if resource["type"] == "global":
        allowed = "admin" in roles and "admin" in PERMISSIONS.get(action, ())
    else:
        space_id = resource.get("space_id")
        if resource["type"] == "space":
            space_id = space_id or resource.get("id")
        allowed = bool(set(roles) & PERMISSIONS.get(action, frozenset())) and space_id in spaces
    return allowed, "allowed by role and scope" if allowed else "role or scope does not permit action"
