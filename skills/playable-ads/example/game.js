const target = document.querySelector("#catch");
const install = document.querySelector("#install");
const status = document.querySelector("#status");
let score = 0;

playableAd.ready(() => {
  status.textContent = "Tap the comet three times";
}, (visible) => {
  target.disabled = !visible || score === 3;
  install.disabled = !visible;
});

target.addEventListener("click", () => {
  score++;
  status.textContent = `${score} / 3 comets caught`;
  target.style.transform = score === 1 ? "translateX(2.5rem)" : "translateX(-2.5rem)";
  if (score !== 3) return;
  target.hidden = true;
  install.hidden = false;
  status.textContent = "Mission complete!";
  playableAd.finish();
});

install.addEventListener("click", (event) => playableAd.install(event));
