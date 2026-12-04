import io

edits = {
    'tests/test_hardware.py': [
        ('statuses["metal"]', 'statuses["recyclable"]'),
        ('statuses["plastic"]', 'statuses["glass_metal"]'),
    ],
    'tests/test_supabase_integration.py': [
        ('queued_event["category"] == "plastic"', 'queued_event["category"] == "recyclable"'),
        ('svc._bin_id_cache["plastic"]', 'svc._bin_id_cache["recyclable"]'),
    ],
    'tests/test_system_integration.py': [
        ('res.bin_id == BinId.GLASS_METAL', 'res.bin_id == BinId.RECYCLABLE'),
        ('db_ev["category"] in ("plastic", "plastic")', 'db_ev["category"] in ("recyclable", "glass_metal")'),
    ],
    'tests/test_deposit_weight.py': [
        ('supabase._bin_id_cache = {"metal": "bin-2"}', 'supabase._bin_id_cache = {"recyclable": "bin-2"}'),
    ],
    'tests/test_classification.py': [
        ('category="glass_metal" if "Bottle" in name else "metal"', 'category="glass_metal" if "Bottle" in name else "recyclable"'),
    ],
}
for f, subs in edits.items():
    s = io.open(f, encoding='utf-8').read()
    o = s
    for a, b in subs:
        s = s.replace(a, b)
    if s != o:
        io.open(f, 'w', encoding='utf-8').write(s)
        print('fixed', f)
