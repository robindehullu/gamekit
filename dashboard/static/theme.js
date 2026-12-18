/* dark by default; the choice is remembered in this browser. A file of its own (not inline: the page's content security
   policy allows scripts from this server only), loaded in <head> so the page does not flash. */
if (localStorage.getItem("gamekit-theme") === "light") document.documentElement.dataset.theme = "light";
