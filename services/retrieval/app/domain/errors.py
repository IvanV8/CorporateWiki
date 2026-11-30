class Problem(Exception):
    def __init__(self, status, code, detail=""):
        self.status, self.code, self.detail = status, code, detail
        super().__init__(code)
