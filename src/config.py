import os
from pathlib import Path

import yaml
from dotenv import load_dotenv


def load_config(config_path: str = None) -> dict:
    if config_path is None:
        config_path = Path(__file__).parent.parent / "config.yaml"

    load_dotenv(Path(__file__).parent.parent / ".env", override=True)

    with open(config_path) as f:
        config = yaml.safe_load(f)

    # Load API keys from environment variables
    config["manifold"]["api_key"] = os.environ.get("MANIFOLD_API_KEY", "")
    config["anthropic_api_key"] = os.environ.get("ANTHROPIC_API_KEY", "")

    # Resolve db_path relative to project root
    project_root = Path(__file__).parent.parent
    db_path = config["general"]["db_path"]
    if not os.path.isabs(db_path):
        config["general"]["db_path"] = str(project_root / db_path)

    return config


def validate_config(config: dict) -> list[str]:
    """Return a list of validation errors (empty = valid)."""
    errors = []

    if not config.get("manifold", {}).get("api_key"):
        errors.append("MANIFOLD_API_KEY environment variable is not set")

    if not config.get("anthropic_api_key"):
        errors.append("ANTHROPIC_API_KEY environment variable is not set")

    risk = config.get("risk", {})
    if risk.get("kelly_fraction", 0) <= 0 or risk.get("kelly_fraction", 0) > 1:
        errors.append("risk.kelly_fraction must be between 0 and 1")

    if risk.get("max_bet_size", 0) <= 0:
        errors.append("risk.max_bet_size must be positive")

    return errors
