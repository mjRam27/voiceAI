// Fills the video slot from BUILD_VIDEO_URL (YouTube, Loom, Vimeo, Google Drive or an .mp4 file),
// or app/web/static/media/build.mp4 if that file exists (the server reports it).
document.addEventListener("app:ready", ({ detail: { cfg } }) => {
  const frame = document.getElementById("videoFrame");
  const mail = document.getElementById("emailLink2");
  if (cfg.contact_email) mail.href = `mailto:${cfg.contact_email}?subject=${encodeURIComponent("About your voice agent build")}`;
  else mail.hidden = true;

  const url = (cfg.build_video_url || "").trim();
  if (!url) return;

  const yt = url.match(/(?:youtube\.com\/(?:watch\?v=|embed\/|shorts\/)|youtu\.be\/)([\w-]{6,})/);
  const loom = url.match(/loom\.com\/(?:share|embed)\/([\w-]+)/);
  const vimeo = url.match(/vimeo\.com\/(?:video\/)?(\d+)/);
  const drive = url.match(/drive\.google\.com\/file\/d\/([\w-]+)/);
  let embed = null;
  if (yt) embed = `https://www.youtube-nocookie.com/embed/${yt[1]}`;
  else if (loom) embed = `https://www.loom.com/embed/${loom[1]}`;
  else if (vimeo) embed = `https://player.vimeo.com/video/${vimeo[1]}`;
  else if (drive) embed = `https://drive.google.com/file/d/${drive[1]}/preview`;

  frame.replaceChildren();
  if (embed) {
    const f = document.createElement("iframe");
    f.src = embed; f.title = "Build walkthrough"; f.allow = "fullscreen; picture-in-picture"; f.allowFullscreen = true;
    frame.appendChild(f);
  } else {
    const v = document.createElement("video");
    v.src = url; v.controls = true; v.preload = "metadata"; v.playsInline = true;
    frame.appendChild(v);
  }
});
