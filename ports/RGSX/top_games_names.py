"""How game titles are compared. No app imports: tools/build_top_games.py uses this too."""
import os
import re
import unicodedata

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "top_games.json")
_EXCLUDED_SOURCES = ("RomHacks", "Virtual Console")
_NOT_GAMES = (".keys", ".txt", ".png", ".m3u")

_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9",
          "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16"}
# Switch 1Fichier rows: "Persona 5 Strikers Incl. 2Dlcs Eur SuperXCi - kaze-nico"
_SCENE_TAG = re.compile(r"(\s+incl\.?\s.*?)?(\s+v\d[\d.]*)?(\s+(eur|usa|asia|jpn|jap|us|eu|world))?\s+(super)?xci\b.*$", re.I)
DISC_TAG = re.compile(r"\s*-?\s*\b(cd|dis[ck])\s*\d+\s*$", re.I)
_DISC_NUMBER = re.compile(r"\b(?:cd|dis[ck])\s*(\d+)\b", re.I)


def is_listed_source(platform_name):
    return not any(word in platform_name for word in _EXCLUDED_SOURCES)


def is_game_row(platform_name, name):
    return is_listed_source(platform_name) and not name.lower().endswith(_NOT_GAMES)


def base_name(name):
    """A name without its folder, from either kind of path."""
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def disc_number(name):
    """The disc a file holds, 0 when it does not name one."""
    found = _DISC_NUMBER.search(name)
    return int(found.group(1)) if found else 0


def _plain(text):
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def match_key(title):
    """Reduce a title to the form used for comparing names."""
    text = _plain(title)
    text = text.replace("&", " and ").replace("+", " plus ").replace("'", "").replace("’", "")
    # "Legend of Zelda, The - A Link to the Past": the article moved after the comma
    text = re.sub(r",\s*(the|an?)\b", " ", text)
    words = re.findall(r"[a-z0-9]+", text)
    if words and words[0] in ("a", "an") and len(words) > 1:
        words = words[1:]
    # The first word stays as is for titles such as "Xi"; X stays because of "Mega Man X".
    words = words[:1] + [_ROMAN.get(w, w) for w in words[1:]]
    return "".join("bros" if w == "brothers" else w for w in words if w != "the")


def title_keys(text):
    """Comparison keys for a name that has no folder or file extension."""
    text = _SCENE_TAG.sub("", text)
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", text)
    text = DISC_TAG.sub("", text.strip())
    # "Bare Knuckle - Ikari no Tetsuken ~ Streets of Rage": two titles for one game
    titles = [text] + text.split(" ~ ") if " ~ " in text else [text]
    return [key for key in map(match_key, titles) if key]


def catalog_keys(name):
    """Comparison keys for a catalog row or a file on disk."""
    text = re.sub(r"\.[A-Za-z0-9]{1,10}$", "", base_name(name))
    return title_keys(re.sub(r"\.wine$", "", text, flags=re.I))


def search_words(text):
    """Words of a title, for a looser search than match_key allows."""
    return {_ROMAN.get(word, word) for word in re.findall(r"[a-z0-9]+", _plain(text))}
