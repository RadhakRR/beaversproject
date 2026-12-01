"""Explicit starter-store setup only; does not enable agents or process requests."""

from beavers_choice.persistence.initialization import main


if __name__ == "__main__":
    raise SystemExit(main())
