"""
API Proxy Server - Keeps GitHub token secure on server side.
Dashboard calls this proxy instead of GitHub directly.
Token never exposed to frontend.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import urllib.request
import os
import sys

class SecureProxyHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == '/api/action':
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                post_data = self.rfile.read(content_length)
                payload = json.loads(post_data.decode('utf-8'))
                
                token = os.environ.get('UI_ACTION_TOKEN')
                if not token:
                    self.send_error(500, "Token not configured")
                    return
                
                repo = payload.get('repo', 'zaghamullah/Cryptodemo')
                data = payload.get('data', {})
                
                req = urllib.request.Request(
                    f"https://api.github.com/repos/{repo}/dispatches",
                    data=json.dumps(data).encode('utf-8'),
                    headers={
                        'Authorization': f'token {token}',
                        'Accept': 'application/vnd.github.v3+json',
                        'Content-Type': 'application/json'
                    },
                    method='POST'
                )
                
                with urllib.request.urlopen(req, timeout=10):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps({'success': True}).encode())
                    
            except Exception as e:
                self.send_error(500, str(e))
        
        elif self.path == '/api/price':
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                post_data = self.rfile.read(content_length)
                payload = json.loads(post_data.decode('utf-8'))
                sym = payload.get('symbol', 'BTCUSDT')
                
                req = urllib.request.Request(
                    f"https://api.binance.com/api/v3/ticker/price?symbol={sym}",
                    headers={'User-Agent': 'price-proxy'}
                )
                
                with urllib.request.urlopen(req, timeout=5) as response:
                    data = json.loads(response.read().decode())
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps(data).encode())
                    
            except Exception as e:
                self.send_error(500, str(e))
        
        else:
            self.send_error(404)
    
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()
    
    def log_message(self, format, *args):
        pass

def run_server(port=8000):
    server = HTTPServer(('0.0.0.0', port), SecureProxyHandler)
    print(f"🔒 Secure API Proxy running on port {port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8000))
    run_server(port)
