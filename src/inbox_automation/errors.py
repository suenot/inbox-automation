class InboxError(Exception):
    """A failure the caller can act on. Exit codes: 2 input or sign-in, 3 nothing was sent, 4 the send is unconfirmed."""

    def __init__(self, code: str, message: str, exit_code: int = 2):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code

    def json(self):
        return {"code": self.code, "message": self.message}


class Refused(InboxError):
    """The network answered the click with a clear no. Nothing left, so the same request may be sent again."""

    def __init__(self, code: str, message: str):
        super().__init__(code, message, 3)
