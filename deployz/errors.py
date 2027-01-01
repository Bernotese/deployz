class DeployzError(Exception):
    """Error with an HTTP status and a hint about what to do next."""

    def __init__(self, message: str, hint: str = "", status: int = 400):
        super().__init__(message)
        self.message, self.hint, self.status = message, hint, status
