"""
Health Monitor - Checks bot health and sends alerts via Telegram.
Monitors state freshness, error rates, open trades, and PnL.
"""
import json
import os
import time
import urllib.request

class HealthMonitor:
    def __init__(self, state_file='data/state.json', dashboard_file='data/dashboard.json'):
        self.state_file = state_file
        self.dashboard_file = dashboard_file
        self.issues = []
    
    def check_state_freshness(self, max_age_minutes=10):
        try:
            mtime = os.path.getmtime(self.state_file)
            age_minutes = (time.time() - mtime) / 60
            if age_minutes > max_age_minutes:
                self.issues.append(f"State file is {age_minutes:.1f} min old")
                return False
            return True
        except Exception:
            self.issues.append("Cannot read state file")
            return False
    
    def check_dashboard_freshness(self, max_age_minutes=10):
        try:
            with open(self.dashboard_file, 'r') as f:
                data = json.load(f)
            age_minutes = (time.time() - data.get('t', 0)) / 60
            if age_minutes > max_age_minutes:
                self.issues.append(f"Dashboard data is {age_minutes:.1f} min old")
                return False
            return True
        except Exception:
            self.issues.append("Cannot read dashboard file")
            return False
    
    def check_error_rate(self, max_errors=10):
        try:
            with open(self.state_file, 'r') as f:
                state = json.load(f)
            errors = state.get('error_count', 0)
            if errors > max_errors:
                self.issues.append(f"High error count: {errors}")
                return False
            return True
        except Exception:
            return True
    
    def check_open_trades(self, max_trades=10):
        try:
            with open(self.state_file, 'r') as f:
                state = json.load(f)
            count = len(state.get('open', {}))
            if count > max_trades:
                self.issues.append(f"Too many open trades: {count}")
                return False
            return True
        except Exception:
            return True
    
    def check_pnl_health(self, max_loss_pct=-20):
        try:
            with open(self.state_file, 'r') as f:
                state = json.load(f)
            pnl = state.get('stats', {}).get('pnl', 0)
            if pnl < max_loss_pct:
                self.issues.append(f"PnL is {pnl:.2f}% (below threshold)")
                return False
            return True
        except Exception:
            return True
    
    def run_all_checks(self):
        self.issues = []
        checks = [
            self.check_state_freshness,
            self.check_dashboard_freshness,
            self.check_error_rate,
            self.check_open_trades,
            self.check_pnl_health
        ]
        results = [check() for check in checks]
        return all(results), self.issues
    
    def send_alert(self, token, chat_id):
        if not token or not chat_id or not self.issues:
            return False
        
        message = "⚠️ <b>Bot Health Alert</b>\n\n"
        message += "Issues detected:\n"
        for issue in self.issues:
            message += f"• {issue}\n"
        message += f"\n⏰ {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}"
        
        try:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            data = {'chat_id': chat_id, 'text': message, 'parse_mode': 'HTML'}
            req = urllib.request.Request(url, data=json.dumps(data).encode(),
                                        headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=10):
                return True
        except Exception:
            return False

def run_health_check():
    monitor = HealthMonitor()
    is_healthy, issues = monitor.run_all_checks()
    
    if is_healthy:
        print("✅ All health checks passed")
        return True
    else:
        print(f"❌ Health issues ({len(issues)}):")
        for issue in issues:
            print(f"  • {issue}")
        
        token = os.environ.get('TELEGRAM_STATUS_TOKEN')
        chat_id = os.environ.get('TELEGRAM_STATUS_CHAT_ID')
        if token and chat_id:
            monitor.send_alert(token, chat_id)
        
        return False

if __name__ == '__main__':
    import sys
    success = run_health_check()
    sys.exit(0 if success else 1)
