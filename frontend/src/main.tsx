const learning = /^\/(?:demo\/)?learn\/?$/.test(window.location.pathname)
void (learning ? import('./learning/main') : import('./application'))
