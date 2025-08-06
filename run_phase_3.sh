# 1. Create safety backup (CRITICAL)
python backup_recovery_setup.py create-azure-backup

# 2. Start migration with monitoring
python enhanced_migration_script.py &
python validation_monitoring_tools.py --tool dashboard

# 3. Watch progress in your browser
# Open: migration_dashboard.html (auto-refreshes every 30 seconds)
