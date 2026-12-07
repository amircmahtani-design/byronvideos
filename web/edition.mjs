// One studio page, two editions. Opened at longs.badmaddangerous.com it presents itself as
// Byron Longs (landscape 16:9 films for standard YouTube); everywhere else nothing changes,
// so films.badmaddangerous.com (portrait Shorts) looks exactly as before.
export const LONGS = /^longs\./i.test(location.hostname);

// Paintings per film. The studio itself accepts up to 20 for both editions; Films keeps showing
// four or five. To give Films more paintings too, change the 5 below (and the help text in index.html).
export const PAINTING_LIMIT = LONGS ? 20 : 5;

// Cloud Run refuses one request above 32 MB, and all paintings go up together.
export const UPLOAD_LIMIT_BYTES = 30 * 1024 * 1024;
const LONG_SIDE = 2400, SHRINK_ABOVE = 1.5 * 1024 * 1024;

// A large painting becomes a high-quality JPEG at most 2400 px on its long side: still sharper than the
// 1920 x 1080 film and the animation's 2048 px input. Small files are sent exactly as chosen.
export async function shrinkPainting(file) {
  if (file.size <= SHRINK_ABOVE) return file;
  const bitmap = await createImageBitmap(file, {imageOrientation: 'from-image'});
  const scale = Math.min(1, LONG_SIDE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bitmap.width * scale); canvas.height = Math.round(bitmap.height * scale);
  const context = canvas.getContext('2d');
  context.fillStyle = '#141416'; context.fillRect(0, 0, canvas.width, canvas.height); // Transparent PNGs sit on charcoal.
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height); bitmap.close();
  const blob = await new Promise((resolve, reject) => canvas.toBlob(b => (b ? resolve(b) : reject(new Error())), 'image/jpeg', 0.9));
  if (blob.size >= file.size) return file;
  return new File([blob], file.name.replace(/\.(png|jpe?g)$/iu, '') + '.jpg', {type: 'image/jpeg'});
}

function text(selector, value) {
  const element = document.querySelector(selector);
  if (element) element.textContent = value;
}

if (LONGS) {
  document.title = document.title.replace('Byron Films', 'Byron Longs');
  document.querySelector('meta[name="apple-mobile-web-app-title"]')?.setAttribute('content', 'Byron Longs');
  // Longs' own icon: a gold widescreen filmstrip on the Films crimson (Films keeps its clapperboard).
  document.querySelector('link[rel="icon"]')?.setAttribute('href', '/longs-icon.svg');
  document.querySelector('link[rel="apple-touch-icon"]')?.setAttribute('href', '/longs-touch-icon.png');
  text('.edition', document.querySelector('.edition')?.textContent === 'Administrator' ? 'Administrator' : 'The long film');
  if (document.querySelector('.wordmark')?.textContent === 'Byron Films') text('.wordmark', 'Byron Longs');
  const title = document.getElementById('page-title');
  if (title) title.innerHTML = 'Make an essay<br>into a long film.';
  text('#page-title + .standfirst', 'Paste your script, add up to twenty landscape paintings in story order, and press Convert. '
    + 'The narration, gentle movement and captions are arranged for you, in widescreen for YouTube.');
  const help = document.getElementById('image-help');
  if (help) help.innerHTML = 'Four to twenty PNG / JPEG files.<br>Landscape (16:9) fills the screen; large pictures are resized for upload.';
  const summary = document.querySelector('#convert-title + p');
  if (summary) summary.innerHTML = summary.innerHTML.replace('portrait MP4', 'landscape 16:9 MP4');
  document.getElementById('images')?.setAttribute('aria-describedby', 'image-help');
}
