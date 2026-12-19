class PeparError(Exception):
    pass


class LLMUnavailable(PeparError):
    pass


class OCRUnavailable(PeparError):
    pass


class Cancelled(Exception):
    pass
