"""
Build the dataset from labelled pictures and train the head and body classifiers.

    python train.py --labels data/labels.csv --images data/images
"""
import argparse

from src.classifier import train_classifier
from src.config import load_config
from src.dataset import build_dataset
from src.features import BODY_FEATURES, HEAD_FEATURES
from src.workdir import work_from_model_dir

parser = argparse.ArgumentParser()
parser.add_argument("--config", default="configs/config.yaml")
parser.add_argument("--labels", default="data/labels.csv")
parser.add_argument("--images", default="data/images")
parser.add_argument("--dataset", default="data/keypoints.csv")
parser.add_argument("--reports", default="evaluation")
parser.add_argument("--skip-build", action="store_true", help="reuse an existing keypoints.csv")
args = parser.parse_args()
work_from_model_dir(args, parser, ["config", "labels", "images", "dataset", "reports"])

config = load_config(args.config)

if not args.skip_build:
    build_dataset(args.labels, args.images, config["models"]["pose"], args.dataset,
                  config["pose"]["min_keypoint_conf"])

train_classifier(args.dataset, "head_label", HEAD_FEATURES,
                 config["models"]["head_classifier"], f"{args.reports}/head")
train_classifier(args.dataset, "body_label", BODY_FEATURES,
                 config["models"]["body_classifier"], f"{args.reports}/body")
