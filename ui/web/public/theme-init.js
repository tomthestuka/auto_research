// Draws the theme before first paint (row F4): the class "dark" on <html> from the saved choice, else the
// system's setting. A same-origin classic script in <head> (the CSP allows no inline script). The key and the
// rule are src/store/theme.ts's, which takes over once the app runs.
(function () {
  var saved = null
  try {
    saved = window.localStorage.getItem('auto_research.theme')
  } catch (e) {
    saved = null
  }
  var dark = saved === 'dark' || saved === 'light'
    ? saved === 'dark'
    : !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches)
  document.documentElement.classList.toggle('dark', dark)
})()
