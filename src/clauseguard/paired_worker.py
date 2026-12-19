"""Host unittest runner. Executed only inside a disposable, isolated process."""
import contextlib
import importlib.util
import json
from pathlib import Path
import sys
import unittest


class Cases(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = {}

    def stopTest(self, test):
        key = test.id().split(".", 1)[-1]
        if key in self.rows:
            raise ValueError("Duplicate test identity")
        if any(t is test for t, _ in self.errors):
            status = "error"
        elif any(t is test for t, _ in self.failures):
            status = "fail"
        elif any(t is test for t, _ in self.skipped + self.expectedFailures) or test in self.unexpectedSuccesses:
            status = "skipped"
        else:
            status = "pass"
        self.rows[key] = status
        super().stopTest(test)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            if issubclass(err[0], test.failureException):
                self.addFailure(test, err)
            else:
                self.addError(test, err)


def main():
    sys.path.insert(0, str(Path.cwd()))
    output = []
    with contextlib.redirect_stdout(sys.stderr):
        for index, filename in enumerate(sys.argv[1:]):
            path = Path(filename)
            sys.path.insert(0, str(path.resolve().parent))
            try:
                spec = importlib.util.spec_from_file_location(f"_paired_{index}", path)
                module = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
                result = Cases()
                unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
                if not result.rows or result.testsRun != len(result.rows) or result.errors or result.skipped:
                    raise ValueError(f"{filename} 存在错误、跳过或没有可执行测试")
                output.extend([filename, key, state] for key, state in result.rows.items())
            finally:
                sys.path.pop(0)
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
