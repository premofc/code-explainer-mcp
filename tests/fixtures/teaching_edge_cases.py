"""Small, safe examples used to check beginner explanations of branches and loops."""


def positive_total(numbers: list[int]) -> int:
    """Add the non-negative numbers and skip negative values."""
    total = 0
    for number in numbers:
        if number < 0:
            continue
        total += number
    return total
