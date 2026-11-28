"""Mosaic rework package."""


def __getattr__(name):
    # Import lazily so `python -m mosaic.app` does not import itself twice.
    if name == "create_app":
        from .app import create_app

        return create_app
    raise AttributeError(name)
