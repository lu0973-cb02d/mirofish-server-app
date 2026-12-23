// 网页组件太旧时读不懂主程序的写法，所以单独检查，这里只用最老的语法。
// 不用 Capacitor 自带的检查：它在安卓 7 上只看装没装 Chrome，不看实际在用的是哪个。
(function () {
  var version = /Chrome\/(\d+)/.exec(navigator.userAgent)
  if (window.androidBridge && version && version[1] < 87) location.replace('webview.html')
})()
