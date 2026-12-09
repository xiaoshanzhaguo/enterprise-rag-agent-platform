"""执行 Dify 阻塞工作流，只交付已明确成功的输出。"""

import math
from urllib.parse import urlsplit

import httpx


class DifyConfigurationError(ValueError):
    pass


class DifyRunNotSucceeded(ValueError):
    pass


def run_workflow(*, base_url: str, api_key: str | None, timeout: float, inputs: dict, user: str) -> dict:
    url = f"{(base_url or '').rstrip('/')}/workflows/run"
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in {'http', 'https'} and parsed.hostname
                 and parsed.username is None and parsed.password is None
                 and not parsed.fragment and not parsed.query and parsed.path.endswith('/v1/workflows/run'))
    except ValueError:
        valid = False
    if not valid or not api_key or not math.isfinite(timeout) or timeout <= 0:
        raise DifyConfigurationError('请检查 Dify API 基础地址、工作流密钥与超时。')

    # 不自动重试或跟随重定向，以免重复触发下游操作或转发应用密钥。
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        response = client.post(
            url, json={'inputs': inputs, 'response_mode': 'blocking', 'user': user},
            headers={'Authorization': f'Bearer {api_key}'},
        )
        response.raise_for_status()
        receipt = response.json()
    run = receipt.get('data') if isinstance(receipt, dict) else None
    if not isinstance(run, dict) or run.get('status') != 'succeeded':
        raise DifyRunNotSucceeded('Dify 未确认工作流运行成功。')
    outputs = run.get('outputs')
    if not isinstance(outputs, dict):
        raise ValueError('Dify 工作流输出无效。')
    return outputs
