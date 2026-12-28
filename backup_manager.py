"""
Backup Manager - Automatic state backup and recovery.
Creates timestamped backups before major operations.
Keeps last 10 backups. Can restore if state is corrupted.
"""
import json
import os
import shutil
from datetime import datetime

BACKUP_DIR = 'data/backups'
MAX_BACKUPS = 10

def ensure_backup_dir():
    os.makedirs(BACKUP_DIR, exist_ok=True)

def backup_state(state_file='data/state.json'):
    """Create timestamped backup of state file."""
    if not os.path.exists(state_file):
        return False
    
    ensure_backup_dir()
    
    try:
        with open(state_file, 'r') as f:
            json.load(f)
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_file = os.path.join(BACKUP_DIR, f"state_{timestamp}.json")
        shutil.copy2(state_file, backup_file)
        
        backups = sorted([f for f in os.listdir(BACKUP_DIR) 
                         if f.startswith('state_') and f.endswith('.json')])
        for old in backups[:-MAX_BACKUPS]:
            os.remove(os.path.join(BACKUP_DIR, old))
        
        return True
    except Exception:
        return False

def restore_from_backup(backup_file=None, state_file='data/state.json'):
    """Restore state from latest backup."""
    ensure_backup_dir()
    
    if backup_file is None:
        backups = sorted([f for f in os.listdir(BACKUP_DIR) 
                         if f.startswith('state_') and f.endswith('.json')])
        if not backups:
            return False
        backup_file = os.path.join(BACKUP_DIR, backups[-1])
    
    try:
        with open(backup_file, 'r') as f:
            json.load(f)
        
        if os.path.exists(state_file):
            backup_state(state_file)
        
        shutil.copy2(backup_file, state_file)
        return True
    except Exception:
        return False

def verify_state_integrity(state_file='data/state.json'):
    """Verify state file is valid and has required structure."""
    try:
        with open(state_file, 'r') as f:
            data = json.load(f)
        required = ['open', 'stats', 'history']
        return all(field in data for field in required)
    except Exception:
        return False

if __name__ == '__main__':
    import sys
    action = sys.argv[1] if len(sys.argv) > 1 else 'verify'
    
    if action == 'backup':
        backup_state()
        print("✅ Backup created")
    elif action == 'restore':
        if restore_from_backup():
            print("✅ Restored from backup")
        else:
            print("❌ Restore failed")
    elif action == 'verify':
        if verify_state_integrity():
            print("✅ State file is valid")
        else:
            print("❌ State file is corrupted")
