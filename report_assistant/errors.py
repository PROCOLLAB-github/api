class ReportError(Exception):
    def __init__(self, detail, status=400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


class Clarification(Exception):
    def __init__(self, message, choices=(), *, slot=None, replacing=None):
        super().__init__(message)
        self.choices = list(choices)
        self.slot = slot
        self.replacing = replacing


class InvalidProposal(Exception):
    """Alice returned an invalid structured result."""
