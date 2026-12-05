// MathLive creates a proxy during module evaluation in an iframe. Its proxy
// posts to window.origin, which is not a valid target origin in an opaque frame.
Object.defineProperty(window, "mathVirtualKeyboard", {
  configurable: true,
  value: Object.assign(new EventTarget(), {
    visible: false,
    boundingRect: new DOMRect(),
    isShifted: false,
    layouts: [],
    editToolbar: "none",
    show() {},
    hide() {},
    update() {},
    updateToolbar() {},
    connect() {},
    disconnect() {},
    executeCommand() { return false; },
    getKeycap() {},
    setKeycap() {},
    getKeyboardLayout() {},
    setKeyboardLayout() {},
  }),
});
