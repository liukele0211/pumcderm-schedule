"""自动更新排班数据：扫描医院网站 → 发现新排班 → 解析 → 更新数据 → 重建HTML"""
import json, os, re, sys, hashlib
import urllib.request

BASE_URL = 'http://www.pumcskin.cn'
LIST_URL = f'{BASE_URL}/list/15.html'
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data')
SCHEDULE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'schedule')
STATUS_FILE = os.path.join(DATA_DIR, 'schedule_fetched.json')  # tracks which URLs we've processed
JSON_FILE = os.path.join(DATA_DIR, 'schedule.json')
HTML_FILE = os.path.join(SCHEDULE_DIR, 'index.html')

def fetch(url, timeout=15):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Referer': BASE_URL
    })
    return urllib.request.urlopen(req, timeout=timeout).read().decode('utf-8')

def discover():
    """扫描列表页，找到所有排班链接"""
    html = fetch(LIST_URL)
    links = re.findall(
        r'<a[^>]*title="([^"]*)"[^>]*href="(' + re.escape(BASE_URL) + r'/list/15/(\d+)\.html)"[^>]*>',
        html
    )
    results = []
    for title, url, sid in links:
        # title like: 专家门诊排班表2026.7.6—7.19
        m = re.search(r'(专家|普通|特需)门诊排班表(\d{4})\.(\d+)\.(\d+)[—\-~](\d+)\.(\d+)', title)
        if m:
            results.append({
                'id': int(sid),
                'url': url,
                'title': title,
                'type': m.group(1) + '门诊',
                'data_type': m.group(1) + '门诊',
                'start': f"{m.group(2)}-{m.group(3).zfill(2)}-{m.group(4).zfill(2)}",
                'end': f"{m.group(2)}-{m.group(5).zfill(2)}-{m.group(6).zfill(2)}",
            })
    return sorted(results, key=lambda x: x['id'], reverse=True)

def parse_table(html, schedule_type):
    """解析HTML排班表"""
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL)
    if len(rows) < 3:
        return []

    # Row 1: date numbers
    hdr1 = re.findall(r'<td[^>]*>(.*?)</td>', rows[1], re.DOTALL)
    dates_raw = [re.sub(r'<[^>]+>', '', c).strip() for c in hdr1]

    # Row 2: weekdays
    hdr2 = re.findall(r'<td[^>]*>(.*?)</td>', rows[2], re.DOTALL)
    wds_raw = [re.sub(r'<[^>]+>', '', c).strip() for c in hdr2]

    # Build col → (day_number, weekday) mapping
    col_map = {}
    date_list = []
    for i, t in enumerate(dates_raw):
        if t.isdigit() and 1 <= int(t) <= 31:
            wd = wds_raw[i] if i < len(wds_raw) else ''
            col_map[i] = (int(t), wd)
            date_list.append(int(t))

    if not col_map:
        return []

    # Find month boundaries (when day number decreases)
    months = []
    prev = 0
    for d in date_list:
        if d < prev:
            months.append(2)  # next month
        else:
            months.append(1)
        prev = d

    # Try to detect base month from title
    title = re.sub(r'<[^>]+>', '', rows[0]).strip()
    year_m = re.search(r'(\d+)年', title)
    year = int(year_m.group(1)) if year_m else 2026
    if year < 100:
        year += 2000

    month_m = re.search(r'(\d+)[月-]', title)
    base_month = int(month_m.group(1)) if month_m else 1

    # Resolve actual dates
    day_to_date = {}
    for (d, wd), m_idx in zip(col_map.values(), months):
        month = base_month + m_idx - 1
        day_to_date[d] = f"{year}-{month:02d}-{d:02d}"

    # Parse data rows
    current_ampm = ''
    current_floor = ''
    records = []

    for row in rows[3:]:
        cells = re.findall(r'<td([^>]*)>(.*?)</td>', row, re.DOTALL)
        cell_texts = [(i, re.sub(r'<[^>]+>', '', c).strip().replace('&nbsp;', ''))
                      for i, (_, c) in enumerate(cells)]

        if not cell_texts:
            continue

        # Check AM/PM indicator
        for col, text in cell_texts:
            if col == 0:
                if text == '上':
                    current_ampm = '上午'
                elif text == '下':
                    current_ampm = '下午'

        # Check floor number
        for col, text in cell_texts:
            if col == 1:
                if text.isdigit():
                    current_floor = text

        # Extract doctor names from date columns
        for col, text in cell_texts:
            if col in col_map and text and len(text) >= 2:
                d, wd = col_map[col]
                date_str = day_to_date.get(d, '')
                if date_str and text not in ('全','停','休','上','下','专','特','普','综','目','肿'):
                    clean_name = re.sub(r'[！!*●★▲▼◆■○◇△☆▶▷◁◀①②③④⑤⑥⑦⑧⑨⑩（）\(\)]+$', '', text).strip()
                    if len(clean_name) >= 2:
                        records.append({
                            '日期': date_str,
                            '星期': wd,
                            '类型': schedule_type,
                            '上下午': current_ampm,
                            '楼层': current_floor,
                            '医生': clean_name,
                        })

    return records

def rebuild_html():
    """将 data/schedule.json 嵌入 index.html"""
    with open(JSON_FILE, encoding='utf-8') as f:
        data = json.load(f)

    template_path = os.path.join(SCHEDULE_DIR, 'index.html')
    if not os.path.exists(template_path):
        print('ERROR: 找不到模板文件')
        return

    with open(template_path, encoding='utf-8') as f:
        html = f.read()

    # Replace the data placeholder
    old_data = re.findall(r'const DATA = \[.*?\];', html, re.DOTALL)
    if old_data:
        new_line = f'const DATA = {json.dumps(data, ensure_ascii=False)};'
        html = html.replace(old_data[0], new_line)

    os.makedirs(os.path.dirname(HTML_FILE), exist_ok=True)
    with open(HTML_FILE, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f'HTML 已重建 ({len(data)} 条记录)')

def main():
    # Load status (which URLs we've already fetched)
    if os.path.exists(STATUS_FILE):
        with open(STATUS_FILE) as f:
            fetched = json.load(f)
    else:
        fetched = {}

    # Load existing data
    if os.path.exists(JSON_FILE):
        with open(JSON_FILE, encoding='utf-8') as f:
            all_data = json.load(f)
    else:
        all_data = []

    print('[SCAN] 扫描排班列表页...')
    schedules = discover()
    print(f'  发现 {len(schedules)} 个排班表:')
    for s in schedules:
        status = '[OK]' if str(s['id']) in fetched else '[NEW]'
        print(f'    {status} [{s["type"]}] {s["start"]}~{s["end"]} (ID: {s["id"]})')

    new_count = 0
    for s in schedules:
        if str(s['id']) in fetched:
            continue

        print(f'\n[DL] 下载 {s["title"]}...')
        try:
            html = fetch(s['url'])
            records = parse_table(html, s['data_type'])
            print(f'  解析出 {len(records)} 条记录')

            # Merge: remove old records for same date range + type
            existing_dates = set()
            for r in records:
                existing_dates.add(r['日期'])

            all_data = [r for r in all_data
                       if not (r['日期'] in existing_dates and r['类型'] == s['data_type'])]
            all_data.extend(records)

            fetched[str(s['id'])] = {
                'title': s['title'],
                'records': len(records),
                'fetched_at': __import__('datetime').datetime.now().isoformat()
            }
            new_count += 1
        except Exception as e:
            print(f'  [FAIL] {e}')

    if new_count == 0:
        print('\n[OK] 没有新的排班表，数据已是最新')
    else:
        # Deduplicate and save
        seen = set()
        clean = []
        for r in all_data:
            key = (r['日期'], r['医生'], r['类型'], r.get('上下午',''))
            if key not in seen:
                seen.add(key)
                clean.append(r)
        clean.sort(key=lambda r: r['日期'])

        with open(JSON_FILE, 'w', encoding='utf-8') as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)

        with open(STATUS_FILE, 'w') as f:
            json.dump(fetched, f, ensure_ascii=False, indent=2)

        print(f'\n[OK] 新增 {new_count} 个排班表，共 {len(clean)} 条记录')
        print(f'  日期范围: {clean[0]["日期"]} ~ {clean[-1]["日期"]}')
        print(f'  医生数: {len(set(r["医生"] for r in clean))}')

    # Always rebuild HTML
    rebuild_html()

    # Summary
    if os.path.exists(JSON_FILE):
        with open(JSON_FILE, encoding='utf-8') as f:
            data = json.load(f)
        dates = sorted(set(r['日期'] for r in data))
        print(f'\n[INFO] 当前数据: {len(data)} 条, {len(dates)} 天, {dates[0]} ~ {dates[-1]}')

if __name__ == '__main__':
    main()
