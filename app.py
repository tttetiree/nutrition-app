import streamlit as st
import pandas as pd
import sqlite3
import plotly.express as px
import uuid
from datetime import datetime
import io
import os

# ReportLab (PDF用)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# ==========================================
# 設定 & 定数
# ==========================================
st.set_page_config(page_title="NutriCalc Pro", page_icon="🥗", layout="wide")

DB_PATH = "nutrition_db.sqlite"
NUTRIENTS = [
    ('energy', 'エネルギー', 'kcal'),
    ('protein', 'たんぱく質', 'g'),
    ('fat', '脂質', 'g'),
    ('calcium', 'カルシウム', 'mg'),
    ('iron', '鉄', 'mg'),
    ('fiber', '食物繊維', 'g'),
    ('salt', '食塩相当量', 'g')
]

# ==========================================
# 1. 単位補正ロジック（g/mg混在・異常値対応）
# ==========================================
def fix_unit_logic(val, mass):
    """
    100gあたりの成分値(val)から、指定分量(mass)の摂取量を計算。
    醤油の14.5%や塩の99.5%といった「%表記/mg表記」を自動でgに矯正する。
    """
    if val is None or val == 0: return 0.0
    v = float(val)
    # 100gあたりの値が100以上の場合は、mg単位か%表記とみなしてgに変換
    actual_per_100g = v / 1000.0 if v >= 100 else v
    return (actual_per_100g * float(mass)) / 100.0

# ==========================================
# 2. データベース管理
# ==========================================
class DBManager:
    def __init__(self):
        self.conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self):
        c = self.conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS ingredients_master (food_id TEXT PRIMARY KEY, name TEXT, category TEXT, energy REAL, protein REAL, fat REAL, salt REAL, calcium REAL, iron REAL, fiber REAL, carbohydrates REAL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS menus (menu_id TEXT PRIMARY KEY, theme TEXT, created_at TEXT, updated_at TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS dishes (dish_id TEXT PRIMARY KEY, menu_id TEXT, name TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS recipe_items (item_id TEXT PRIMARY KEY, dish_id TEXT, food_id TEXT, mass REAL)''')
        self.conn.commit()

    def is_master_empty(self):
        count = pd.read_sql_query("SELECT COUNT(*) as count FROM ingredients_master", self.conn).iloc[0]['count']
        return count == 0

    def update_master(self, df):
        c = self.conn.cursor()
        c.execute("DELETE FROM ingredients_master")
        for _, r in df.iterrows():
            c.execute("INSERT INTO ingredients_master VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (str(r['id']), r['name'], r.get('category',''), r['energy'], r['protein'], r['fat'], r['salt'], r.get('calcium',0), r.get('iron',0), r.get('fiber',0), r.get('carbohydrates',0)))
        self.conn.commit()
        st.cache_data.clear()

    def load_menus(self):
        return pd.read_sql_query("SELECT * FROM menus ORDER BY updated_at DESC", self.conn)

    def load_full_menu(self, menu_id):
        m = dict(pd.read_sql_query("SELECT * FROM menus WHERE menu_id=?", self.conn, params=[menu_id]).iloc[0])
        dishes = pd.read_sql_query("SELECT * FROM dishes WHERE menu_id=?", self.conn, params=[menu_id])
        m['dishes'] = []
        for _, dr in dishes.iterrows():
            d_obj = {'dish_id': dr['dish_id'], 'name': dr['name'], 'items': []}
            items_raw = pd.read_sql_query("""
                SELECT r.food_id, r.mass, m.name, m.energy, m.protein, m.fat, m.calcium, m.iron, m.fiber, m.salt, m.carbohydrates 
                FROM recipe_items r JOIN ingredients_master m ON r.food_id = m.food_id WHERE r.dish_id=?""", self.conn, params=[dr['dish_id']])
            for _, r in items_raw.iterrows():
                mass = float(r['mass'])
                ratio = mass / 100.0
                d_obj['items'].append({
                    'food_id': r['food_id'], 'name': r['name'], 'mass': mass,
                    'energy': r['energy'] * ratio, 'protein': r['protein'] * ratio,
                    'fat': r['fat'] * ratio, 'calcium': r['calcium'] * ratio,
                    'iron': r['iron'] * ratio, 'fiber': r['fiber'] * ratio,
                    'salt': fix_unit_logic(r['salt'], mass),
                    'carbohydrates': r.get('carbohydrates', 0) * ratio
                })
            m['dishes'].append(d_obj)
        return m

    def save_menu(self, menu_data):
        c = self.conn.cursor()
        mid = menu_data['menu_id']
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        c.execute("DELETE FROM recipe_items WHERE dish_id IN (SELECT dish_id FROM dishes WHERE menu_id=?)", (mid,))
        c.execute("DELETE FROM dishes WHERE menu_id=?", (mid,))
        c.execute("DELETE FROM menus WHERE menu_id=?", (mid,))
        c.execute("INSERT INTO menus VALUES (?,?,?,?)", (mid, menu_data['theme'], menu_data.get('created_at', now), now))
        for d in menu_data['dishes']:
            c.execute("INSERT INTO dishes VALUES (?,?,?)", (d['dish_id'], mid, d['name']))
            for item in d['items']:
                c.execute("INSERT INTO recipe_items VALUES (?,?,?,?)", (str(uuid.uuid4()), d['dish_id'], item['food_id'], item['mass']))
        self.conn.commit()

    def delete_menu(self, mid):
        c = self.conn.cursor()
        c.execute("DELETE FROM recipe_items WHERE dish_id IN (SELECT dish_id FROM dishes WHERE menu_id=?)", (mid,))
        c.execute("DELETE FROM dishes WHERE menu_id=?", (mid,))
        c.execute("DELETE FROM menus WHERE menu_id=?", (mid,))
        self.conn.commit()

    @st.cache_data(show_spinner=False)
    def search_ingredients(_self, keyword):
        return pd.read_sql_query("SELECT * FROM ingredients_master WHERE name LIKE ? LIMIT 50", _self.conn, params=[f'%{keyword}%'])

db = DBManager()

# ==========================================
# 3. フォント & PDF
# ==========================================
@st.cache_resource
def get_japanese_font():
    font_paths = ["C:/Windows/Fonts/msgothic.ttc", "/System/Library/Fonts/AquaKana.ttc", "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf", "IPAexGothic.ttf"]
    for path in font_paths:
        if os.path.exists(path):
            try:
                font_name = "JP_FONT"
                pdfmetrics.registerFont(TTFont(font_name, path))
                return font_name
            except: continue
    return "Helvetica"

def create_pdf(menu_data):
    buffer = io.BytesIO()
    f_name = get_japanese_font()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=12*mm, rightMargin=12*mm, topMargin=15*mm)
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='JP', fontName=f_name, fontSize=8, leading=10))
    styles.add(ParagraphStyle(name='JPBold', fontName=f_name, fontSize=9, leading=11, fontStyle='Bold'))
    styles.add(ParagraphStyle(name='HeaderUnit', fontName=f_name, fontSize=8, leading=9, alignment=1, fontStyle='Bold'))
    styles.add(ParagraphStyle(name='JPTitle', fontName=f_name, fontSize=18, alignment=1, spaceAfter=20))
    
    elements = [Paragraph(f"献立レポート: {menu_data['theme']}", styles['JPTitle'])]
    n_keys = [n[0] for n in NUTRIENTS]
    total_all = {k: 0.0 for k in n_keys}

    for dish in menu_data['dishes']:
        elements.append(Paragraph(f"■ {dish['name']}", styles['JPBold']))
        header = [Paragraph("項目・栄養素", styles['JPBold']), Paragraph("分量", styles['JPBold'])]
        for n in NUTRIENTS: header.append(Paragraph(f"<font size='6'>{n[1]}</font><br/>{n[2]}", styles['HeaderUnit']))
        table_data = [header]
        dish_total = {k: 0.0 for k in n_keys}
        for i in dish['items']:
            table_data.append([Paragraph(f"<b>{i['name']}</b>", styles['JP']), "", "", "", "", "", "", "", ""])
            row = ["", f"{i['mass']:.0f}g"]
            for k in n_keys:
                val = i.get(k, 0)
                row.append(f"{val:.1f}")
                dish_total[k] += val
                total_all[k] += val
            table_data.append(row)
        sub_row = [Paragraph("<b>【料理小計】</b>", styles['JP']), ""]
        for k in n_keys: sub_row.append(f"{dish_total[k]:.1f}")
        table_data.append(sub_row)
        t = Table(table_data, colWidths=[40*mm, 15*mm] + [18*mm]*7)
        t.setStyle(TableStyle([('FONT', (0,0), (-1,-1), f_name), ('GRID', (0,0), (-1,-1), 0.5, colors.grey), ('BACKGROUND', (0,0), (-1,0), colors.lightgrey), ('BACKGROUND', (0,-1), (-1,-1), colors.lightyellow), ('VALIGN', (0,0), (-1,0), 'MIDDLE'), ('ALIGN', (2,1), (-1,-1), 'RIGHT')]))
        for idx in range(1, len(dish['items'])*2, 2): t.setStyle(TableStyle([('SPAN', (0, idx), (-1, idx)), ('BACKGROUND', (0, idx), (-1, idx), colors.whitesmoke)]))
        elements.append(t); elements.append(Spacer(1, 10*mm))

    elements.append(Paragraph("<b>■ 献立全体の合計値</b>", styles['JPBold']))
    summary_header = [Paragraph(f"<font size='6'>{n[1]}</font><br/>{n[2]}", styles['HeaderUnit']) for n in NUTRIENTS]
    summary_values = [f"{total_all[k]:.1f}" for k in n_keys]
    st_table = Table([summary_header, summary_values], colWidths=[25*mm]*7)
    st_table.setStyle(TableStyle([('FONT', (0,0), (-1,-1), f_name), ('GRID', (0,0), (-1,-1), 1, colors.black), ('BACKGROUND', (0,0), (-1,0), colors.lightgrey), ('ALIGN', (0,0), (-1,-1), 'CENTER'), ('VALIGN', (0,0), (-1,-1), 'MIDDLE')]))
    elements.append(st_table)
    doc.build(elements); buffer.seek(0)
    return buffer

# ==========================================
# 4. 画面レンダラー
# ==========================================
def render_admin():
    st.title("⚙️ DB管理")
    file = st.file_uploader("食材Excelアップロード", type=['xlsx'])
    if file and st.button("データベース更新"): db.update_master(pd.read_excel(file)); st.success("更新しました！")

def render_dashboard():
    st.title("📋 ダッシュボード")
    if st.button("➕ 新規献立作成", type="primary"):
        st.session_state.current_menu = {'menu_id': str(uuid.uuid4()), 'theme': '新しい献立', 'dishes': []}
        st.session_state.view = 'editor'; st.rerun()
    for _, row in db.load_menus().iterrows():
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([3,1,1,1])
            c1.write(f"### {row['theme']}\n最終更新: {row['updated_at']}")
            if c2.button("✏️ 編集", key=f"e_{row['menu_id']}"): st.session_state.current_menu = db.load_full_menu(row['menu_id']); st.session_state.view = 'editor'; st.rerun()
            if c3.button("🗑️ 削除", key=f"d_{row['menu_id']}"): db.delete_menu(row['menu_id']); st.rerun()

def render_editor():
    menu = st.session_state.current_menu
    st.title("📝 献立編集")
    if st.button("💾 保存して分析へ", type="primary"): db.save_menu(menu); st.session_state.view = 'result'; st.rerun()
    menu['theme'] = st.text_input("献立タイトル", value=menu['theme'])
    if st.button("＋ 料理追加"): menu['dishes'].append({'dish_id': str(uuid.uuid4()), 'name': '新しい料理', 'items': []}); st.rerun()
    for d_idx, dish in enumerate(menu['dishes']):
        with st.expander(f"🍳 {dish['name']}", expanded=True):
            c_d1, c_d2 = st.columns([4,1])
            dish['name'] = c_d1.text_input("料理名", value=dish['name'], key=f"dn_{dish['dish_id']}")
            if c_d2.button("❌ 削除", key=f"del_d_{dish['dish_id']}"): menu['dishes'].pop(d_idx); st.rerun()
            sk = st.text_input("食材検索", key=f"sk_{dish['dish_id']}")
            if sk:
                res = db.search_ingredients(sk)
                if not res.empty:
                    sel = st.selectbox("検索結果", res['name'].tolist(), key=f"sel_{dish['dish_id']}")
                    mass = st.number_input("分量(g)", value=100.0, key=f"m_{dish['dish_id']}")
                    if st.button("食材追加", key=f"add_{dish['dish_id']}"):
                        t = res[res['name'] == sel].iloc[0]
                        ratio = mass / 100.0
                        dish['items'].append({
                            'food_id': t['food_id'], 'name': t['name'], 'mass': mass,
                            'energy': t['energy'] * ratio, 'protein': t['protein'] * ratio,
                            'fat': t['fat'] * ratio, 'calcium': t['calcium'] * ratio,
                            'iron': t['iron'] * ratio, 'fiber': t['fiber'] * ratio,
                            'salt': fix_unit_logic(t['salt'], mass),
                            'carbohydrates': t.get('carbohydrates',0) * ratio
                        })
                        st.rerun()
            for i_idx, item in enumerate(dish['items']):
                ic1, ic2, ic3 = st.columns([3,1,1])
                ic1.write(f"・{item['name']}"); ic2.write(f"{item['mass']}g")
                if ic3.button("🗑️", key=f"di_{dish['dish_id']}_{i_idx}"): dish['items'].pop(i_idx); st.rerun()

def render_result():
    menu = st.session_state.current_menu
    st.title(f"📊 分析: {menu['theme']}")
    if st.button("⬅️ 編集に戻る"): st.session_state.view = 'editor'; st.rerun()
    n_keys = [n[0] for n in NUTRIENTS]
    totals = {k: 0.0 for k in n_keys}
    for d in menu['dishes']:
        for i in d['items']:
            for k in n_keys: totals[k] += i.get(k, 0)
    m_cols = st.columns(len(NUTRIENTS))
    for idx, n in enumerate(NUTRIENTS): m_cols[idx].metric(n[1], f"{totals[n[0]]:.1f}{n[2]}")
    st.divider()
    if st.button("📄 PDFレポートを生成"):
        pdf = create_pdf(menu); st.download_button("📥 ダウンロード", pdf, f"{menu['theme']}.pdf", "application/pdf")

def main():
    if 'view' not in st.session_state: st.session_state.view = 'dashboard'
    st.sidebar.title("🥗 NutriCalc Pro")
    if st.sidebar.button("🏠 ホーム"): st.session_state.view = 'dashboard'; st.rerun()
    if st.sidebar.button("⚙️ DB管理"): st.session_state.view = 'admin'; st.rerun()
    if db.is_master_empty() and st.session_state.view != 'admin': st.warning("DB管理から食材Excelを読み込んでください")
    elif st.session_state.view == 'dashboard': render_dashboard()
    elif st.session_state.view == 'editor': render_editor()
    elif st.session_state.view == 'result': render_result()
    elif st.session_state.view == 'admin': render_admin()

if __name__ == "__main__": main()