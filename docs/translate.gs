// crypto-bot のニュースを日本語にする Google Apps Script (無料)
// 使い方: script.google.com の新しいプロジェクトに貼り付け、下の TOKEN を
// 自分で決めた半角英数字16文字以上に変えて「ウェブアプリ」としてデプロイする。
// 変えた TOKEN は公開しないこと。
var TOKEN = 'ここを書き換える';

function doPost(e) {
  var body = JSON.parse(e.postData.contents);
  if (TOKEN.length < 16 || body.token !== TOKEN) return reply({ error: 'unauthorized' });
  var texts = (body.texts || []).slice(0, 20);
  return reply({
    translations: texts.map(function (text) {
      return LanguageApp.translate(String(text).slice(0, 500), 'en', 'ja');
    })
  });
}

function reply(data) {
  return ContentService.createTextOutput(JSON.stringify(data))
    .setMimeType(ContentService.MimeType.JSON);
}
