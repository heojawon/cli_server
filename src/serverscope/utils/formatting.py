import unicodedata


def safe_terminal_text(value: object) -> str:
    """Render remote or user-provided data without terminal control characters."""
    output: list[str] = []
    for character in str(value):
        if character == "\n":
            output.append(character)
        elif character == "\t":
            output.append("    ")
        elif unicodedata.category(character).startswith("C"):
            output.append(f"\\u{ord(character):04x}")
        else:
            output.append(character)
    return "".join(output)
