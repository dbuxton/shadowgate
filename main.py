"""Entry point for running both proxy and dashboard together."""

from shadowgate.cli import cmd_serve
import argparse

if __name__ == "__main__":
    args = argparse.Namespace(host="0.0.0.0", proxy_port=8080, dash_port=8081)
    cmd_serve(args)
