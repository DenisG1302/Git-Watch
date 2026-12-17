'use strict';
(() => {
  const sky = document.querySelector('.sky');
  const plane = sky.querySelector('.sky-plane');
  const stars = sky.querySelector('.stars');
  const toggle = document.getElementById('motion-toggle');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const pointer = matchMedia('(pointer: fine)');
  let visible = true, paused = false;
  try { paused = preferenceStorage?.getItem('gitwatch.sky') === 'paused'; } catch {}

  function createStars() {
    if (stars.childElementCount || reduce.matches) return;
    const count = innerWidth < 700 ? 18 : 46;
    for (let i=0; i<count; i++) {
      const star = document.createElement('b');
      const x = Math.random();
      const size = i%5 === 0 ? 2 : 1;
      star.style.width = star.style.height = size+'px';
      star.style.left = (100*x)+'%';
      star.style.top = (14 + Math.random()*(47-36*x))+'%';
      star.style.animationDelay = (-10*Math.random())+'s';
      star.style.animationDuration = (3+Math.random()*5)+'s';
      stars.append(star);
    }
  }

  function parallax(event) {
    plane.style.setProperty('--x', (event.clientX / innerWidth - .5)*14+'px');
    plane.style.setProperty('--y', (event.clientY / innerHeight - .5)*10+'px');
  }
  function update() {
    const still = paused || !visible || document.hidden || reduce.matches;
    sky.classList.toggle('still', still);
    if (!still) createStars();
    if (!still && pointer.matches) window.addEventListener('pointermove', parallax, {passive:true});
    else window.removeEventListener('pointermove', parallax);
    const label = t(paused ? 'playMotion' : 'pauseMotion');
    toggle.title = label;
    toggle.setAttribute('aria-label', label);
    toggle.firstElementChild.className = paused ? 'icon play' : 'icon pause';
  }
  toggle.addEventListener('click', () => {
    paused = !paused;
    try { preferenceStorage?.setItem('gitwatch.sky', paused ? 'paused' : 'playing'); } catch {}
    update();
  });
  document.addEventListener('languagechange', update);
  document.addEventListener('visibilitychange', update);
  reduce.addEventListener('change', update);
  pointer.addEventListener('change', update);
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; update(); }).observe(sky);
  }
  update();
})();
