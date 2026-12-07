"""Permanent cell names relative to the original A1, independent of screen pixels."""
import re


def coord(x, y):
    number = x + 1 if x >= 0 else -x
    letters = ""
    while number:
        number, digit = divmod(number - 1, 26)
        letters = chr(65 + digit) + letters
    return ("-" if x < 0 else "") + letters + str(y + 1)


def parse_coord(text):
    match = re.fullmatch(r"(-?)([A-Z]+)(-?\d+)", text.upper())
    if not match:
        raise ValueError(f"无法识别格号 {text}")
    sign, letters, row = match.groups()
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - 64
    return (-number if sign else number - 1), int(row) - 1
