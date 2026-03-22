import requests

url = 'https://api.bitget.com/api/v2/mix/market/ticker?symbol=BTCUSDT&productType=USDT-FUTURES'
r = requests.get(url, timeout=10)
data = r.json()

price = data["data"][0]["lastPr"]
print("BTCの現在価格は", price, "USDTです")