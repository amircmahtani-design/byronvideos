"""What the narrator reads: the story without its heading lines or web links.

  - heading: at the top, before the story begins, the title and byline lines are set aside:
    a line starting with '#', a "by …" / "written by …" line, or a short line (at most 15
    words) with no sentence-ending punctuation that is followed by a blank line or directly
    by a byline ("A Grief of Her Own" with "by Lord Byron" on the next line). The very first
    line is also the title when the story starts straight beneath it with a new sentence (a
    capital letter or an opening quote); a next line starting in lower case means the first
    line is just a wrapped line of the story. Emphasis marks
    that email leaves around a bold title (*Title*, _Title_) are dropped from the heading;
  - links: Markdown links keep their visible label; http(s)/www addresses are removed anywhere;
    a line that is only web addresses (including plain ones such as badmaddangerous.com),
    optionally with a short label such as "Read more:", is dropped. A plain domain name
    inside a sentence stays, because it is part of the story's wording.
Runs of blank lines become one paragraph break. What was set aside is reported back so the
page can show it; story wording is otherwise unchanged. web/core.mjs mirrors these rules
for the preview shown before Convert.
"""
import re

from .engine import narration_text

URL = re.compile(r'(?:https?://|www\.)\S+', re.I)
DOMAIN = re.compile(r'\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|co|uk|io|info|blog|me|art|eu|es|ae)\b(?:/\S*)?', re.I)


def link_only(line):
    """(link count, True) when the line is only web addresses, optionally with a short label."""
    count = len(URL.findall(line)) + len(DOMAIN.findall(URL.sub('', line)))
    rest = DOMAIN.sub('', URL.sub('', line)).strip(' \t:-–—|·')
    label = len(rest.split()) <= 4 and DOMAIN.sub('', URL.sub('', line)).rstrip(' \t').endswith(':')
    return count, bool(count) and (not re.search(r'[^\W\d_]', rest) or label)
SENTENCE_END = re.compile(r'[.!?…:;,"\'”’)]$')
BYLINE = re.compile(r'(?:written\s+|words\s+)?by\s+\S', re.I)
HEADING_LINES = 4


EMPHASIS = re.compile(r'^[*_~]+|[*_~]+$')


def is_byline(line):
    line = EMPHASIS.sub('', line.strip()).strip()
    return bool(BYLINE.match(line)) and len(line.split()) <= 8




def starts_sentence(line):
    """True when the line's first letter is a capital (quotes and dashes before it are fine)."""
    letter = next((c for c in line if c.isalpha()), '')
    return letter.isupper()


def is_heading(line, following, first=False):
    line = EMPHASIS.sub('', line.strip()).strip()
    if line.startswith('#') or is_byline(line):
        return True
    after = EMPHASIS.sub('', following.strip()).strip()
    return (len(line.split()) <= 15 and not SENTENCE_END.search(line)
            and (not after or is_byline(after) or (first and starts_sentence(after))))


SMALL_WORDS = {'a', 'an', 'and', 'at', 'by', 'for', 'in', 'of', 'on', 'or', 'the', 'to', 'with'}
SERIES_TITLE = re.compile(r'^(?P<series>[^:]+?):\s+(?P<title>\S.*)$')


def split_series_title(script):
    """A first line "Series Name: Story Title" (e.g. "Wicked Little Tales: Aren't You Dead?") followed by the story
    becomes two lines: the series as the heading (on the title card), the story title as the story's first line
    (read aloud, and shown under the title on the card). Anything else is returned unchanged."""
    lines = script.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    filled = [i for i, line in enumerate(lines) if line.strip()]
    if len(filled) < 2:
        return script
    first = filled[0]
    line = EMPHASIS.sub('', lines[first].strip()).strip()
    match = SERIES_TITLE.match(line)
    if not match or line.startswith('#') or len(line.split()) > 15:
        return script
    series, title = match['series'].strip(), match['title'].strip()
    words = series.split()
    if not (1 <= len(words) <= 6 and not SENTENCE_END.search(series) and len(title.split()) <= 10 and starts_sentence(title)
            and all(w[:1].isupper() or w.lower() in SMALL_WORDS for w in words) and words[0][:1].isupper()):
        return script
    lines[first] = series + '\n\n' + title
    return '\n'.join(lines)


def prepare_story(script):
    """Return (narrated text, skipped) where skipped = {'heading': [lines], 'links': int}."""
    lines = narration_text(split_series_title(script)).replace('\r\n', '\n').replace('\r', '\n').split('\n')
    skipped = {'heading': [], 'links': 0}
    seen = 0
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if seen == HEADING_LINES:
            break
        seen += 1
        if link_only(line)[1]:
            continue  # A link-only line; removed with the other links below.
        if not is_heading(line, lines[index + 1] if index + 1 < len(lines) else '', first=not skipped['heading']):
            break  # The story has begun.
        clean = EMPHASIS.sub('', line.strip().lstrip('#').strip()).strip()
        if ('title' not in skipped and not BYLINE.match(clean) and any(not BYLINE.match(h) for h in skipped['heading'])):
            # A second title line under the first ("Wicked Little Tales", then "The Villa at Serafina"): the story's own
            # title. It stays in the story (read aloud, first line) and goes under the series on the opening card.
            skipped['title'] = clean
            continue
        skipped['heading'].append(clean)
        lines[index] = ''
    out, separator = [], None
    for line in lines:
        count, only = link_only(line)
        if only:
            skipped['links'] += count
            continue
        found = URL.findall(line)  # Full web addresses inside a sentence; plain domain names there stay as wording.
        if found:
            skipped['links'] += len(found)
            line = URL.sub('', line)
            if not re.search(r'[^\W\d_]', line):
                continue
        line = line.rstrip()
        if not line.strip():
            if separator:
                separator = '\n\n'
            continue
        if separator:
            out.append(separator)
        out.append(line); separator = '\n'
    narrated = ''.join(out)
    if not narrated.strip():
        raise ValueError('There is no story left to read once the heading and links are set aside.')
    return narrated, skipped
