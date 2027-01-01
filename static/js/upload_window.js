// The window that sends the exports (upload_send.js) while the panel goes on in the one it was opened from: that hands it the files.
addEventListener("message", event => {
    if (event.origin === location.origin && event.data?.exports) uploadSend.add(event.data.exports);
});
document.querySelector("[data-send]").addEventListener("sent", event => {
    if (event.detail) setTimeout(() => window.close(), 1500);
});
window.opener?.postMessage("uploads-ready", location.origin);
