import os
import re

import yaml

_ENV_VAR = re.compile(r"\$\{(\w+)\}")


def _expand_env(text, path):
    """Replace ${NAME} with the environment variable NAME (e.g. a camera password)."""
    missing = sorted({name for name in _ENV_VAR.findall(text) if name not in os.environ})
    if missing:
        raise RuntimeError(f"{path} needs these environment variables: {', '.join(missing)} "
                           f"(PowerShell: $env:{missing[0]} = \"...\")")
    return _ENV_VAR.sub(lambda match: os.environ[match.group(1)], text)


def load_config(path="configs/config.yaml"):
    with open(path) as file:
        return yaml.safe_load(_expand_env(file.read(), path))
