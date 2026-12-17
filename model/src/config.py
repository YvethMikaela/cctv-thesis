import yaml


def load_config(path="configs/config.yaml"):
    with open(path) as file:
        return yaml.safe_load(file)
