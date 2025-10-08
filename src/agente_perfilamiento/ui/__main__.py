"""Module entrypoint for `python -m agente_perfilamiento.ui`."""

from agente_perfilamiento.ui.simple_tk_ui import run_ui


def main() -> None:
    """Launch the retro chat UI."""
    run_ui()


if __name__ == "__main__":
    main()
