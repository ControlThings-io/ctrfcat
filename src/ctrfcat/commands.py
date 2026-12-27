"""The ctrfcat command."""

from ctrfcat.app import RfcatApp


def main():
    """Run the terminal interface, or commands given with -c or -f."""
    try:
        RfcatApp().run()
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
