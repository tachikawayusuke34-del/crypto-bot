// ログイン切れ (401) になったら、ログイン画面へ移動する。
(function () {
  const originalFetch = window.fetch.bind(window);
  window.fetch = function (...args) {
    return originalFetch(...args).then(res => {
      if (res.status === 401 && res.url.startsWith(location.origin)) {
        location.assign('/login?next=' + encodeURIComponent(location.pathname));
        // 呼び出し元が「成功」と表示しないよう、結果を返さない
        return new Promise(() => {});
      }
      return res;
    });
  };
})();
