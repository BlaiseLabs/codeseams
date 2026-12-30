"""Run the shop from the command line."""

from shop.report import report


def main():
    """Print the report for every item."""
    print(report(["tea", "cake", "jam"]))


if __name__ == "__main__":
    main()
