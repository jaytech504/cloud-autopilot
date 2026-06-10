class ApprovalStore:
    """Simple in-memory store for HiTL decisions when orchestrator reference isn't available."""
    def __init__(self):
        self._decisions: dict[str, bool] = {}

    def set(self, action_id: str, approved: bool):
        self._decisions[action_id] = approved

    def get(self, action_id: str) -> bool | None:
        return self._decisions.pop(action_id, None)


approval_store = ApprovalStore()
