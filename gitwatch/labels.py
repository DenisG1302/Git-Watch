"""User-defined monitor labels, independent of Git version tags."""
import unicodedata

from .hosts import InputError


def _invalid_character(char):
    # Preserve the joiners used in emoji and connected scripts.
    category = unicodedata.category(char)
    return (char == ',' or category in ('Cc', 'Cs', 'Zl', 'Zp')
            or (category == 'Cf' and char not in '\u200c\u200d'))


def validate_labels(value):
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InputError('Укажи теги списком.')
    labels = []
    seen = set()
    for raw in value:
        if any(_invalid_character(char) for char in raw):
            raise InputError('Теги не могут содержать запятые, переносы строк или управляющие символы.')
        label = ' '.join(unicodedata.normalize('NFC', raw).strip().removeprefix('#').split())
        if not label.strip(' \u200c\u200d') or label.startswith('#') or len(label) > 32:
            raise InputError('Укажи от 1 до 32 символов в каждом теге.')
        key = label.casefold()
        if key not in seen:
            seen.add(key)
            labels.append(label)
            if len(labels) > 10:
                raise InputError('Можно добавить до 10 тегов на одно отслеживание.')
    return labels
