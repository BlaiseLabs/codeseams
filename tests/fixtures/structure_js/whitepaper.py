"""The whitepaper examples that Python can express, ported with the same scores."""


def get_words(number):
    """Whitepaper score 1, with match standing in for switch."""
    match number:
        case 1:
            return "one"
        case 2:
            return "a couple"
        case 3:
            return "a few"
        case _:
            return "lots"


def my_method(condition1, condition2):
    """Whitepaper score 9."""
    try:
        if condition1:
            for _ in range(10):
                while condition2:
                    condition2 = False
    except ValueError as error:
        if condition2:
            return error
    return None
