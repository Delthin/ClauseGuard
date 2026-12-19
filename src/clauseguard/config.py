"""Local model settings and non-destructive first-run configuration."""
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import load_dotenv

PACKAGE_ROOT = Path(__file__).resolve().parent
DEFAULT_ENV = {
    'LLM_MODEL': 'glm-5.3-flash',
    'LLM_API_BASE': 'https://open.bigmodel.cn/api/coding/paas/v4',
    'LLM_API_MODE': 'chat_completions',
    'LLM_API_KEY': '',
    'LLM_HEADERS_JSON': '{}',
    'LLM_TIMEOUT_SECONDS': '120',
}

def initialize_env(path: Path) -> bool:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(''.join(key + '=' + value + '\n' for key, value in DEFAULT_ENV.items()))
    return True

@dataclass(frozen=True)
class ModelSettings:
    model: str
    api_base: str
    api_key: str = field(repr=False)
    api_mode: str = 'chat_completions'
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    timeout: float = 120

    def __post_init__(self):
        if self.api_mode not in {'chat_completions', 'responses'}:
            raise ValueError('LLM_API_MODE 须为 chat_completions 或 responses')
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError('LLM_TIMEOUT_SECONDS 须为正的有限秒数')
        if not isinstance(self.headers, dict) or not all(
            isinstance(k, str) and k and isinstance(v, str)
            and not any(c in k + v for c in ('\r', '\n', '\x00'))
            for k, v in self.headers.items()
        ):
            raise ValueError('LLM_HEADERS_JSON 须为不含换行的字符串键值对象')
        if self.api_base:
            try:
                url = urlsplit(self.api_base)
                valid = url.scheme in {'http', 'https'} and url.hostname and not (url.username or url.password or url.query or url.fragment)
                url.port
            except ValueError:
                valid = False
            if not valid:
                raise ValueError('LLM_API_BASE 须为有效 HTTP(S) 端点，凭据放在密钥或请求头配置中')

    @classmethod
    def from_env(cls) -> 'ModelSettings':
        load_dotenv(Path.cwd() / '.env', override=False)
        values = {key: os.getenv(key, default) for key, default in DEFAULT_ENV.items()}
        try:
            headers = json.loads(values['LLM_HEADERS_JSON'])
        except ValueError as exc:
            raise ValueError('LLM_HEADERS_JSON 不是有效 JSON 对象') from exc
        try:
            timeout = float(values['LLM_TIMEOUT_SECONDS'])
        except ValueError as exc:
            raise ValueError('LLM_TIMEOUT_SECONDS 须为正的有限秒数') from exc
        return cls(model=values['LLM_MODEL'].strip(), api_base=values['LLM_API_BASE'].strip(),
                   api_key=values['LLM_API_KEY'].strip(), api_mode=values['LLM_API_MODE'].strip(),
                   headers=headers, timeout=timeout)

    @property
    def available(self) -> bool:
        return bool(self.api_key and self.model and self.api_base)

    def redact(self, text: str) -> str:
        for value in [self.api_key, *self.headers.values()]:
            if value:
                text = text.replace(value, '[REDACTED]')
        return text[:1200]
