import os

MODEL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def work_from_model_dir(args, parser, path_args):
    """
    Switch to model\\ so the default paths (configs/, models/, data/, evaluation/ ...)
    are found wherever a script is started from (e.g. VS Code's Run button uses the
    workspace root). Paths typed on the command line still mean "relative to where
    you started": they are made absolute first. URLs and webcam numbers are left alone.
    """
    for name in path_args:
        value = getattr(args, name)
        typed = value != parser.get_default(name)
        if typed and isinstance(value, str) and "://" not in value and not value.isdigit():
            setattr(args, name, os.path.abspath(value))
    os.chdir(MODEL_DIR)
