"""Source-checkout compatibility wrapper for the packaged API launcher."""
from api.launcher import DenyAllTools, create_app, main


if __name__ == "__main__":
    raise SystemExit(main())
