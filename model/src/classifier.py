import os

import joblib
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import GroupShuffleSplit

from src.features import FEATURE_NAMES
from src.reporting import save_confusion_matrix


def new_forest(seed):
    return RandomForestClassifier(n_estimators=300, class_weight="balanced", random_state=seed)


def train_classifier(dataset_csv, label_column, feature_names, model_path, report_dir,
                     test_size=0.25, seed=42):
    """
    Train one classifier (head or body).
    Writes classification_report.txt, metrics.csv, confusion_matrix.png and
    test_results.csv to report_dir, evaluated on participants held out of training.
    """
    data = pd.read_csv(dataset_csv)
    x, y, groups = data[feature_names], data[label_column], data["participant"]
    os.makedirs(report_dir, exist_ok=True)

    print(f"\n=== {label_column} classifier ===")
    print(f"Samples: {len(data)} | participants: {groups.nunique()}")
    print(y.value_counts().to_string())

    if groups.nunique() >= 2:
        # Split by participant so the same person is never in both train and test.
        splitter = GroupShuffleSplit(n_splits=1, test_size=test_size, random_state=seed)
        train_idx, test_idx = next(splitter.split(x, y, groups))

        clf = new_forest(seed).fit(x.iloc[train_idx], y.iloc[train_idx])
        true = y.iloc[test_idx]
        predicted = clf.predict(x.iloc[test_idx])

        labels = sorted(y.unique())
        text = classification_report(true, predicted, labels=labels, zero_division=0)
        print("\nHeld-out participants:\n" + text)
        with open(os.path.join(report_dir, "classification_report.txt"), "w") as file:
            file.write(text)

        report = classification_report(true, predicted, labels=labels, zero_division=0, output_dict=True)
        pd.DataFrame(report).transpose().to_csv(os.path.join(report_dir, "metrics.csv"))

        matrix = confusion_matrix(true, predicted, labels=labels)
        save_confusion_matrix(matrix, labels, labels,
                              os.path.join(report_dir, "confusion_matrix.png"),
                              f"{label_column} classifier (held-out participants)")

        pd.DataFrame({"participant": groups.iloc[test_idx].values, "true": true.values,
                      "predicted": predicted}).to_csv(os.path.join(report_dir, "test_results.csv"), index=False)
        print(f"Reports saved to {report_dir}/")
    else:
        print("WARNING: only one participant, so no honest test split is possible.")

    # Final model uses all data.
    final = new_forest(seed).fit(x, y)
    joblib.dump({"model": final, "feature_names": feature_names}, model_path)
    print(f"Saved classifier to {model_path}")


def load_classifier(path):
    return joblib.load(path)


def predict_batch(bundle, features_list):
    """
    Predict for many students at once. features_list = one full feature list per student
    (FEATURE_NAMES order). Returns [(label, confidence), ...] in the same order.
    One call for the whole frame is far faster than one call per student.
    """
    if not features_list:
        return []
    table = pd.DataFrame(features_list, columns=FEATURE_NAMES)[bundle["feature_names"]]
    model = bundle["model"]
    probabilities = model.predict_proba(table)
    best = probabilities.argmax(axis=1)
    return [(str(model.classes_[column]), float(probabilities[row, column]))
            for row, column in enumerate(best)]


def predict_behavior(bundle, features):
    """One student. Returns (label, confidence)."""
    return predict_batch(bundle, [features])[0]
