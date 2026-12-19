"""Match credited music and verify the selected track outside the picker."""
import re
import unicodedata


def _key(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def matches_music(song, credit, title="", artist=""):
    if not (title.strip() or artist.strip()) or not song.strip():
        return False
    if title.strip() and _key(title) != _key(song):
        return False
    # Never count a keyword in the title or a lookalike display name as a credit.
    return not artist.strip() or _key(artist) in {
        _key(person) for person in re.split(r"[、/＆&,，]", credit)
    }


def verify_choice(music, title, artist, displayed):
    if not title and not artist:
        return
    if not music or not matches_music(music["song"], music["credit"], title, artist):
        raise RuntimeError("曲库未匹配指定歌曲或歌手，已停止发布")
    if _key(displayed) != _key(music["song"]):
        raise RuntimeError("编辑器未保留已选歌曲，已停止发布")
