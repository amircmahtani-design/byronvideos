// One studio page, two editions. Opened at longs.badmaddangerous.com it presents itself as
// Byron Longs (landscape 16:9 films for standard YouTube); everywhere else nothing changes,
// so films.badmaddangerous.com (portrait Shorts) looks exactly as before.
export const LONGS = /^longs\./i.test(location.hostname);

function text(selector, value) {
  const element = document.querySelector(selector);
  if (element) element.textContent = value;
}

if (LONGS) {
  document.title = document.title.replace('Byron Films', 'Byron Longs');
  document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute('content', 'Byron Longs');
  text('.edition', document.querySelector('.edition')?.textContent === 'Administrator' ? 'Administrator' : 'The long film');
  if (document.querySelector('.wordmark')?.textContent === 'Byron Films') text('.wordmark', 'Byron Longs');
  const title = document.getElementById('page-title');
  if (title) title.innerHTML = 'Make an essay<br>into a long film.';
  text('#page-title + .standfirst', 'Paste your script, add four or five landscape paintings, and press Convert. '
    + 'The narration, gentle movement and captions are arranged for you, in widescreen for YouTube.');
  const summary = document.querySelector('#convert-title + p');
  if (summary) summary.innerHTML = summary.innerHTML.replace('portrait MP4', 'landscape 16:9 MP4');
}
