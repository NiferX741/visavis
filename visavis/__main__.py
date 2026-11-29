"""Lance l'interface Visavis sur cette machine."""

from __future__ import annotations

import argparse

from visavis.server import serve


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="visavis",
        description="Contrôle d'écran de PC à PC, en connexion directe.",
    )
    parser.add_argument("--port", type=int, default=47291, help="port de l'interface locale (défaut : 47291)")
    parser.add_argument("--no-browser", action="store_true", help="ne pas ouvrir la fenêtre")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port invalide")
    serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
