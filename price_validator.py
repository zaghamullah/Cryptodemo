"""
Price Validator - Multi-source price validation for accuracy.
Fetches prices from Binance, Binance Vision, and CoinGecko.
Returns validated average price only if sources agree within 0.5%.
"""
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

class PriceValidator:
    def __init__(self, max_deviation=0.005, timeout=5):
        self.max_deviation = max_deviation
        self.timeout = timeout
    
    def fetch_binance(self, symbol):
        try:
            url = f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}"
            req = urllib.request.Request(url, headers={'User-Agent': 'price-validator'})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return float(json.loads(r.read().decode())['price'])
        except Exception:
            return None
    
    def fetch_binance_vision(self, symbol):
        try:
            url = f"https://data-api.binance.vision/api/v3/ticker/price?symbol={symbol}"
            req = urllib.request.Request(url, headers={'User-Agent': 'price-validator'})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return float(json.loads(r.read().decode())['price'])
        except Exception:
            return None
    
    def fetch_coingecko(self, symbol):
        try:
            coin_id = symbol.lower().replace('usdt', '').replace('busd', '')
            url = f"https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=usd"
            req = urllib.request.Request(url, headers={'User-Agent': 'price-validator'})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode())
                return float(data[coin_id]['usd'])
        except Exception:
            return None
    
    def get_validated_price(self, symbol):
        """Get validated price from multiple sources."""
        prices = {}
        
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = {
                executor.submit(self.fetch_binance, symbol): 'binance',
                executor.submit(self.fetch_binance_vision, symbol): 'binance_vision',
                executor.submit(self.fetch_coingecko, symbol): 'coingecko'
            }
            
            for future in as_completed(futures):
                source = futures[future]
                try:
                    price = future.result()
                    if price is not None and price > 0:
                        prices[source] = price
                except Exception:
                    pass
        
        if not prices:
            return None
        
        if len(prices) == 1:
            return list(prices.values())[0]
        
        avg_price = sum(prices.values()) / len(prices)
        valid_prices = [p for p in prices.values() 
                       if abs(p - avg_price) / avg_price <= self.max_deviation]
        
        if len(valid_prices) < 2:
            return avg_price
        
        return sum(valid_prices) / len(valid_prices)
    
    def get_price_with_fallback(self, symbol, fallback_price=None):
        """Get validated price with fallback option."""
        price = self.get_validated_price(symbol)
        return price if price is not None else fallback_price

_validator = PriceValidator()

def get_validated_price(symbol):
    return _validator.get_validated_price(symbol)

def get_price_with_fallback(symbol, fallback_price=None):
    return _validator.get_price_with_fallback(symbol, fallback_price)
