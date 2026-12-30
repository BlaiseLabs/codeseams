"""Read trait rules, check them and write them back out, all in one file that grew too big."""

PACKAGE_NAME = "tangle"
COMMENT_MARK = "#"
SEPARATOR = ":"
TRAITS = {
    "brave": "faces danger",
    "calm": "keeps steady",
    "kind": "helps others",
    "loud": "speaks up",
    "quiet": "listens first",
}


def tokenize(line):
    """Split one rule line into words, dropping comments and blank space."""
    text = line.split(COMMENT_MARK, 1)[0]
    words = []
    for raw in text.replace(SEPARATOR, f" {SEPARATOR} ").split():
        word = raw.strip()
        if word:
            words.append(word)
    return words


def parse_line(line):
    """Turn one rule line into a (name, traits) pair, or None for a blank line."""
    words = tokenize(line)
    if not words:
        return None
    if SEPARATOR not in words:
        raise ValueError(f"rule has no {SEPARATOR}: {line!r}")
    cut = words.index(SEPARATOR)
    name = " ".join(words[:cut])
    traits = [word.lower() for word in words[cut + 1:]]
    unknown = [trait for trait in traits if not is_trait(trait)]
    if unknown:
        raise ValueError(f"unknown traits {unknown} in {emit_text(name)}")
    return name, traits


def parse_block(text):
    """Parse every rule in a block of text into a dict from name to traits."""
    rules = {}
    for number, line in enumerate(text.splitlines(), 1):
        try:
            parsed = parse_line(line)
        except ValueError as error:
            raise ValueError(f"line {number}: {error}") from error
        if parsed is None:
            continue
        name, traits = parsed
        rules = merge_rules(rules, {name: traits})
    return rules


def parse_dealbreakers(text):
    """Find the rules marked as dealbreakers, which start with an exclamation mark."""
    found = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("!"):
            continue
        parsed = parse_line(stripped[1:])
        if parsed is not None:
            name, traits = parsed
            found = merge_rules(found, {name: sorted(set(traits))})
    return found


def merge_rules(first, second):
    """Join two rule dicts, keeping every trait once and in order."""
    merged = {name: list(traits) for name, traits in first.items()}
    for name, traits in second.items():
        target = merged.setdefault(name, [])
        for trait in traits:
            if trait not in target:
                target.append(trait)
    return merged


def is_trait(word):
    """Say whether a word names a trait in the catalogue."""
    return word in TRAITS


def is_number(word):
    """Say whether a word is a whole number."""
    return word.isdigit()


def is_name(word):
    """Say whether a word can start a rule name."""
    return bool(word) and word[0].isalpha() and not is_trait(word.lower())


def is_blank(line):
    """Say whether a rule line holds nothing but a comment or spaces."""
    return not tokenize(line)


def count_traits(rules):
    """Count how often each trait is used across the rules."""
    counts = {}
    for traits in rules.values():
        for trait in traits:
            if is_trait(trait):
                counts[trait] = counts.get(trait, 0) + 1
    return counts


def emit_text(name):
    """Quote a rule name for a message."""
    return f'"{name}"'


def emit_words(words):
    """Join words with single spaces, the way every written rule spells them."""
    return " ".join(word for word in words if word)


def emit_line(name, traits):
    """Write one rule back as a line of text."""
    words = [trait for trait in traits if is_trait(trait)]
    return emit_words([name, SEPARATOR, emit_words(words)])


def emit_block(rules):
    """Write every rule back as text, in name order, one per line."""
    lines = []
    for name in sorted(rules):
        lines.append(emit_line(name, rules[name]))
    return "\n".join(lines)


def emit_summary(rules):
    """Write a short summary of the rules, with the most used trait first."""
    counts = count_traits(rules)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    parts = [f"{trait} x{count}" for trait, count in ordered]
    return emit_words([f"{len(rules)} rules.", ", ".join(parts)])


def emit_round_trip(text):
    """Parse a block and write it again, to show nothing is lost."""
    rules = parse_block(text)
    again = parse_block(emit_block(rules))
    if again != rules:
        raise ValueError("round trip changed the rules")
    return emit_block(again)


def describe_trait(trait):
    """Say what a trait means in plain words."""
    meaning = TRAITS.get(trait)
    if meaning is None:
        return f"{trait} is not a known trait"
    return f"{trait} {meaning}"


def trait_names():
    """Return every trait name in the catalogue, sorted."""
    return sorted(TRAITS)


def load_plugin_traits(lines):
    """Read extra traits from plugin lines such as 'bold: takes risks' and return them as a dict."""
    extra = {}
    for line in lines:
        if is_blank(line):
            continue
        name, _, meaning = line.partition(SEPARATOR)
        key = name.strip().lower()
        if not key or is_number(key):
            raise ValueError(f"bad plugin trait {line!r}")
        extra[key] = meaning.strip()
    return extra


def catalogue_report(rules):
    """List each trait with its meaning and how many rules use it."""
    counts = count_traits(rules)
    lines = []
    for trait in trait_names():
        used = counts.get(trait, 0)
        lines.append(emit_words([describe_trait(trait), f"({used} rules)"]))
    return "\n".join(lines)


def check_rules(text):
    """Return the problems in a block of rules, as plain sentences."""
    problems = []
    for number, line in enumerate(text.splitlines(), 1):
        if not tokenize(line):
            continue
        try:
            parse_line(line)
        except ValueError as error:
            problems.append(f"line {number}: {error}")
    return problems
