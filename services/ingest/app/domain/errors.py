class Problem(Exception):
    def __init__(self, status, code, detail=''):
        self.status, self.code, self.detail = status, code, detail

class PipelineError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)
