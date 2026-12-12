"""
S5 (Eren Görkem Çolak, 4 Dec): what the shared contract means for a running application.

The 4 Dec library run passed the smoke test 9/9, but a second user saw an empty book list: every rule we
gave said "store user_id and use the logged-in user", so the model filtered the shared catalogue by owner.
Nothing in the contract said which records everyone sees and which belong to one user, and the smoke test
used one user, so it could not notice.

This module turns a contract into an explicit application model that the Master's backend
(scaffold.complete_backend), the smoke test and the page all share:

- tables: fields, main field (title / name), visibility ("shared": every user sees every row, e.g. books;
  "private": each user sees only their own rows, e.g. loans), link fields (loans.book_id -> books) and
  whether a link is exclusive (a borrowed book cannot be borrowed again until it is returned);
- endpoints: the role of every contract endpoint (create, list, get, update, delete, link = borrow / join /
  rate a thing, close = return / cancel, state = complete / approve, nested list, mine, search, summary).

Deterministic and pure: no model call, no I/O. The planner may say which tables are shared or private
(entity "visibility"); otherwise names decide (books / events / products shared, loans / orders / todos private).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

AUTH_TABLES = ("users", "user", "accounts", "members", "customers")
AUTH_SEGMENTS = ("register", "signup", "sign-up", "sign_up", "login", "signin", "sign-in", "sign_in", "token",
                 "logout", "auth")
PREFIX_SEGMENTS = ("api", "v1", "v2")
MINE_SEGMENTS = ("me", "my", "mine")
SEARCH_SEGMENTS = ("search", "find", "filter", "ara")
QUERY_FIELDS = ("q", "query", "search", "keyword", "keywords", "term", "text")

SQL_TYPES = {"integer": "INTEGER", "int": "INTEGER", "real": "REAL", "float": "REAL", "decimal": "REAL",
             "numeric": "REAL", "number": "REAL", "double": "REAL", "boolean": "INTEGER", "bool": "INTEGER"}
MAIN_FIELD_NAMES = ("title", "name", "full_name", "username", "subject", "label", "headline", "content",
                    "description", "text", "comment", "body")

# Records each user keeps for themselves (one user's loans, orders, to-dos, appointments...)
PRIVATE_TABLES = {
    "loans", "borrowings", "rentals", "orders", "order_items", "carts", "cart_items", "bookings", "reservations",
    "appointments", "enrollments", "attendances", "registrations", "participations", "memberships", "tasks",
    "todos", "todo_items", "notes", "expenses", "incomes", "transactions", "budgets", "payments", "habits",
    "habit_logs", "workouts", "meals", "diaries", "diary_entries", "journals", "journal_entries", "goals",
    "reminders", "subscriptions", "favorites", "favourites", "wishlists", "wishlist_items", "likes", "follows",
    "applications", "tickets", "adoptions", "votes", "pets", "vehicles", "contacts", "bookmarks", "events_joined",
}
# Link records that every user may read (reviews of a book are for everyone)
PUBLIC_LINK_TABLES = {"reviews", "comments", "ratings", "posts", "messages", "answers", "replies", "questions",
                      "feedbacks", "testimonials"}
# A link that holds the thing: while it is active nobody else can take the same thing
EXCLUSIVE_WORDS = ("loan", "borrow", "lend", "rent", "checkout", "odunc", "kira")
# A user joins / follows a thing once; a second active link by the same user is refused
MEMBERSHIP_WORDS = ("attend", "join", "enrol", "enroll", "register", "participat", "member", "follow", "like",
                    "favorit", "favourit", "subscri", "wishlist", "bookmark", "vote")

# Verbs that end a link (the thing is given back / the booking is cancelled) and the state they write
CLOSE_VERBS = {
    "return": "iade edildi", "iade": "iade edildi", "giveback": "iade edildi", "give_back": "iade edildi",
    "cancel": "iptal edildi", "iptal": "iptal edildi", "leave": "ayrıldı", "unjoin": "ayrıldı",
    "unregister": "ayrıldı", "unenroll": "ayrıldı", "unenrol": "ayrıldı", "unsubscribe": "ayrıldı",
    "unfollow": "ayrıldı", "unlike": "ayrıldı", "remove": "kaldırıldı",
}
# Verbs that change the state of a record but keep it active
STATE_VERBS = {
    "complete": "tamamlandı", "completed": "tamamlandı", "done": "tamamlandı", "finish": "tamamlandı",
    "close": "kapatıldı", "approve": "onaylandı", "accept": "onaylandı", "confirm": "onaylandı",
    "reject": "reddedildi", "decline": "reddedildi", "pay": "ödendi", "ship": "kargolandı",
    "deliver": "teslim edildi", "archive": "arşivlendi", "publish": "yayınlandı", "start": "başladı",
    "activate": "etkin", "deactivate": "pasif", "resolve": "çözüldü", "read": "okundu", "toggle": "değişti",
    "mark": "işaretlendi", "check": "işaretlendi", "uncheck": "işaret kaldırıldı", "reopen": "aktif",
}
INACTIVE_STATES = ("iade edildi", "iptal edildi", "ayrıldı", "kaldırıldı", "reddedildi")
ACTIVE_STATE = "aktif"
STATE_FIELD = "durum"
# 12 Dec: an English specification gets an English state column and values
EN_VALUES = {"aktif": "active", "tamamlandı": "done", "iade edildi": "returned", "iptal edildi": "cancelled",
             "ayrıldı": "left", "kaldırıldı": "removed", "kapatıldı": "closed", "onaylandı": "approved",
             "reddedildi": "rejected", "ödendi": "paid", "kargolandı": "shipped", "teslim edildi": "delivered",
             "arşivlendi": "archived", "yayınlandı": "published", "başladı": "started", "etkin": "active",
             "pasif": "inactive", "çözüldü": "resolved", "okundu": "read", "değişti": "changed",
             "işaretlendi": "checked", "işaret kaldırıldı": "unchecked", "kullanımda": "in use"}
STATE_FIELD_NAMES = ("status", "state", "durum")
# Word stems a date / boolean field carries when it belongs to a verb (return_date, is_completed...)
VERB_FIELD_STEMS = {
    "return": ("return", "iade", "back"), "iade": ("return", "iade"), "cancel": ("cancel", "iptal"),
    "iptal": ("cancel", "iptal"), "complete": ("complet", "done", "finish", "end"), "done": ("done", "complet"),
    "finish": ("finish", "complet", "end"), "pay": ("paid", "pay"), "approve": ("approv",),
    "deliver": ("deliver",), "ship": ("ship",), "read": ("read",), "leave": ("leave", "left", "end"),
}
# Link table the planner meant when it wrote only POST /books/{id}/borrow
VERB_TABLES = {
    "borrow": "loans", "lend": "loans", "loan": "loans", "checkout": "loans", "rent": "rentals",
    "attend": "attendances", "join": "participations", "participate": "participations", "enroll": "enrollments",
    "enrol": "enrollments", "register": "registrations", "book": "bookings", "reserve": "reservations",
    "order": "orders", "buy": "orders", "purchase": "orders", "rate": "ratings", "review": "reviews",
    "comment": "comments", "like": "likes", "favorite": "favorites", "favourite": "favorites",
    "follow": "follows", "vote": "votes", "apply": "applications", "subscribe": "subscriptions",
    "adopt": "adoptions", "odunc": "loans", "odunc_al": "loans", "oduncal": "loans", "kirala": "rentals",
    "katil": "participations", "kaydol": "enrollments", "rezerve": "reservations", "rezervasyon": "reservations",
    "siparis": "orders", "abone": "subscriptions",
}
# What an exclusive link makes of the thing while it is active (shown on the book row)
HELD_LABELS = (("loan", "ödünçte"), ("borrow", "ödünçte"), ("lend", "ödünçte"), ("odunc", "ödünçte"),
               ("checkout", "ödünçte"), ("rent", "kirada"), ("kira", "kirada"))


# Turkish names the page shows (the planner gives entity labels; fields and actions come from here)
TABLE_LABELS = {
    "books": "Kitaplar", "loans": "Ödünç aldıklarım", "rentals": "Kiraladıklarım", "events": "Etkinlikler",
    "attendances": "Katıldıklarım", "participations": "Katıldıklarım", "registrations": "Kayıtlarım",
    "enrollments": "Kayıtlarım", "tasks": "Görevler", "todos": "Yapılacaklar", "todo_items": "Yapılacaklar",
    "notes": "Notlar", "products": "Ürünler", "orders": "Siparişlerim", "order_items": "Sipariş kalemleri",
    "recipes": "Tarifler", "reviews": "Yorumlar", "comments": "Yorumlar", "ratings": "Puanlar",
    "appointments": "Randevularım", "pets": "Evcil hayvanlar", "doctors": "Doktorlar", "patients": "Hastalar",
    "courses": "Kurslar", "classes": "Dersler", "lessons": "Dersler", "students": "Öğrenciler",
    "teachers": "Öğretmenler", "posts": "Gönderiler", "categories": "Kategoriler", "expenses": "Harcamalar",
    "incomes": "Gelirler", "habits": "Alışkanlıklar", "workouts": "Antrenmanlar", "tickets": "Biletlerim",
    "reservations": "Rezervasyonlarım", "bookings": "Rezervasyonlarım", "rooms": "Odalar", "hotels": "Oteller",
    "vehicles": "Araçlar", "cars": "Araçlar", "movies": "Filmler", "songs": "Şarkılar", "dishes": "Yemekler",
    "menu_items": "Menü", "employees": "Çalışanlar", "departments": "Departmanlar", "projects": "Projeler",
    "contacts": "Kişiler", "messages": "Mesajlar", "questions": "Sorular", "answers": "Cevaplar",
    "scores": "Skorlar", "results": "Sonuçlar", "items": "Kayıtlar", "favorites": "Favorilerim",
    "likes": "Beğendiklerim", "goals": "Hedefler", "reminders": "Hatırlatıcılar", "jobs": "İş ilanları",
    "applications": "Başvurularım", "suppliers": "Tedarikçiler", "customers": "Müşteriler",
    "stocks": "Stoklar", "inventory": "Envanter", "games": "Oyunlar", "players": "Oyuncular", "teams": "Takımlar",
    "matches": "Maçlar", "members": "Üyeler", "authors": "Yazarlar", "trainers": "Eğitmenler",
    "memberships": "Üyeliklerim", "payments": "Ödemeler", "invoices": "Faturalar", "transactions": "İşlemler",
    "exams": "Sınavlar", "grades": "Notlar", "subjects": "Dersler", "assignments": "Ödevler",
    "homeworks": "Ödevler", "quizzes": "Testler", "surveys": "Anketler", "polls": "Anketler", "votes": "Oylar",
    "meals": "Öğünler", "diaries": "Günlük", "diary_entries": "Günlük", "journals": "Günlük",
    "journal_entries": "Günlük", "budgets": "Bütçeler", "chores": "Ev işleri", "habit_logs": "Alışkanlık kayıtları",
    "shifts": "Vardiyalar", "visits": "Ziyaretler", "trips": "Geziler", "flights": "Uçuşlar",
    "albums": "Albümler", "photos": "Fotoğraflar", "videos": "Videolar", "playlists": "Çalma listeleri",
    "bookmarks": "Yer imleri", "wishlists": "İstek listem", "complaints": "Şikayetler", "requests": "Talepler",
    "issues": "Sorunlar", "bugs": "Hatalar", "adoptions": "Sahiplendiklerim", "animals": "Hayvanlar",
    "plants": "Bitkiler", "medicines": "İlaçlar", "prescriptions": "Reçeteler", "clubs": "Kulüpler",
    "venues": "Mekanlar", "restaurants": "Restoranlar", "articles": "Makaleler", "news": "Haberler",
    "warehouses": "Depolar", "shipments": "Kargolar", "parcels": "Kargolar", "carts": "Sepetim",
    "cart_items": "Sepetim", "follows": "Takip ettiklerim", "subscriptions": "Aboneliklerim",
    "borrowings": "Ödünç aldıklarım", "sessions": "Seanslar", "schedules": "Programlar", "notifications": "Bildirimler",
}
FIELD_LABELS = {
    "title": "Başlık", "name": "Ad", "full_name": "Ad soyad", "first_name": "Ad", "last_name": "Soyad",
    "username": "Kullanıcı adı", "email": "E-posta", "phone": "Telefon", "address": "Adres",
    "description": "Açıklama", "content": "İçerik", "body": "İçerik", "text": "Metin", "author": "Yazar",
    "isbn": "ISBN", "publisher": "Yayınevi", "year": "Yıl", "published_year": "Yayın yılı", "genre": "Tür",
    "category": "Kategori", "price": "Fiyat", "quantity": "Adet", "stock": "Stok", "amount": "Tutar",
    "total": "Toplam", "total_price": "Toplam fiyat", "date": "Tarih", "due_date": "Son teslim",
    "start_date": "Başlangıç", "end_date": "Bitiş", "loan_date": "Ödünç tarihi", "borrow_date": "Ödünç tarihi",
    "return_date": "İade tarihi", "created_at": "Eklenme", "updated_at": "Güncellenme", "time": "Saat",
    "start_time": "Başlangıç saati", "end_time": "Bitiş saati", "location": "Yer", "place": "Yer",
    "capacity": "Kapasite", "status": "Durum", "state": "Durum", "durum": "Durum", "rating": "Puan",
    "score": "Skor", "grade": "Not", "class_name": "Sınıf", "class_level": "Sınıf", "group_name": "Grup", "order_no": "Sıra",
    "from_place": "Nereden", "to_place": "Nereye", "number": "Numara", "student_number": "Öğrenci numarası", "subject": "Ders",
    "plate_number": "Plaka", "comment": "Yorum", "note": "Not", "notes": "Notlar", "completed": "Tamamlandı",
    "is_completed": "Tamamlandı", "done": "Tamamlandı", "priority": "Öncelik", "species": "Tür", "breed": "Cins",
    "age": "Yaş", "weight": "Kilo", "height": "Boy", "gender": "Cinsiyet", "birth_date": "Doğum tarihi",
    "color": "Renk", "size": "Beden", "brand": "Marka", "model": "Model", "plate": "Plaka",
    "ingredients": "Malzemeler", "instructions": "Yapılışı", "cooking_time": "Pişirme süresi",
    "servings": "Porsiyon", "duration": "Süre", "level": "Seviye", "instructor": "Eğitmen", "teacher": "Öğretmen",
    "doctor": "Doktor", "reason": "Sebep", "image_url": "Görsel", "url": "Bağlantı", "link": "Bağlantı",
    "tags": "Etiketler", "city": "Şehir", "country": "Ülke", "salary": "Maaş", "position": "Pozisyon",
    "department": "Departman", "company": "Şirket", "player": "Oyuncu", "player_name": "Oyuncu",
    "value": "Değer", "result": "Sonuç", "expression": "İşlem", "question": "Soru", "answer": "Cevap",
    "input": "Girdi", "output": "Çıktı", "operation": "İşlem", "player1": "1. oyuncu", "player2": "2. oyuncu",
    "winner": "Kazanan", "moves": "Hamle sayısı", "attempts": "Deneme sayısı", "time_seconds": "Süre (sn)",
    "seconds": "Süre (sn)", "points": "Puan", "level_reached": "Ulaşılan seviye", "from_unit": "Birimden",
    "to_unit": "Birime", "correct": "Doğru", "wrong": "Yanlış", "total_questions": "Soru sayısı",
    "ekleyen": "Ekleyen", "appointment_date": "Randevu tarihi", "event_date": "Etkinlik tarihi",
    "order_date": "Sipariş tarihi", "unit": "Birim", "budget": "Bütçe", "deadline": "Son tarih",
    "user_id": "Kullanıcı", "message": "Mesaj", "subject": "Konu", "summary": "Özet", "pages": "Sayfa", "page_count": "Sayfa sayısı",
}
ACTION_LABELS = {
    "borrow": "Ödünç al", "loan": "Ödünç al", "lend": "Ödünç ver", "checkout": "Ödünç al", "rent": "Kirala",
    "return": "İade et", "iade": "İade et", "give_back": "İade et", "attend": "Katıl", "join": "Katıl",
    "participate": "Katıl", "enroll": "Kaydol", "enrol": "Kaydol", "register": "Kaydol", "leave": "Ayrıl",
    "unjoin": "Ayrıl", "unregister": "Kaydı sil", "cancel": "İptal et", "iptal": "İptal et",
    "complete": "Tamamla", "done": "Tamamla", "finish": "Bitir", "approve": "Onayla", "accept": "Kabul et",
    "confirm": "Onayla", "reject": "Reddet", "decline": "Reddet", "pay": "Öde", "order": "Sipariş ver",
    "buy": "Satın al", "purchase": "Satın al", "book": "Rezervasyon yap", "reserve": "Rezervasyon yap",
    "rate": "Puan ver", "review": "Yorum yap", "reviews": "Yorum yap", "comment": "Yorum yap",
    "comments": "Yorum yap", "ratings": "Puan ver", "like": "Beğen", "likes": "Beğen", "unlike": "Beğenme",
    "favorite": "Favorilere ekle", "favorites": "Favorilere ekle", "follow": "Takip et",
    "unfollow": "Takibi bırak", "vote": "Oy ver", "apply": "Başvur", "subscribe": "Abone ol",
    "unsubscribe": "Abonelikten çık", "adopt": "Sahiplen", "ship": "Kargola", "deliver": "Teslim et",
    "archive": "Arşivle", "publish": "Yayınla", "start": "Başlat", "read": "Okundu", "remove": "Kaldır",
    "close": "Kapat", "reopen": "Yeniden aç", "resolve": "Çözüldü", "activate": "Etkinleştir",
    "deactivate": "Pasifleştir", "toggle": "Değiştir", "mark": "İşaretle", "check": "İşaretle",
}
# 6 Dec (event planning test): DELETE /events/{id}/attend kept the verb "attend", so the page showed two
# "Katıl" buttons. The button that takes a link back says what it undoes.
UNDO_LABELS = {
    "attend": "Katılımı iptal et", "join": "Ayrıl", "participate": "Ayrıl", "enroll": "Kaydı sil",
    "enrol": "Kaydı sil", "register": "Kaydı sil", "borrow": "İade et", "loan": "İade et", "checkout": "İade et",
    "rent": "İade et", "like": "Beğeniyi geri al", "likes": "Beğeniyi geri al", "favorite": "Favorilerden çıkar",
    "favorites": "Favorilerden çıkar", "follow": "Takibi bırak", "subscribe": "Abonelikten çık",
    "book": "Rezervasyonu iptal et", "reserve": "Rezervasyonu iptal et", "vote": "Oyu geri al",
    "apply": "Başvuruyu geri çek", "adopt": "Sahiplenmeyi iptal et",
}
UNDO_TEXTS = {"Ayrıl", "Kaydı sil", "İptal et", "Kaldır", "Takibi bırak", "Abonelikten çık", "Beğenme", "İade et"}


ROLE_LABELS = {"create": "Ekle", "list": "Listele", "search": "Ara", "mine": "Benimkiler", "get": "Göster",
               "update": "Kaydet", "delete": "Sil", "unlink": "Kaldır", "link": "Ekle", "summary": "Özet",
               "me": "Profilim", "nested": "Göster", "close": "Kapat", "close_via": "Kapat", "state": "Güncelle"}


def ident(name: Any) -> str:
    return re.sub(r"[^a-z0-9_]", "_", str(name or "").strip().lower()).strip("_") or "field"


# 12 Dec: a field called "class", "order" or "from" stopped the whole app: it is a word of Python or of SQL there
RESERVED = frozenset("""and as assert async await break class continue def del elif else except finally for from global if import in is
lambda nonlocal not or pass raise return try while with yield add all alter autoincrement between case cast check collate commit
constraint create current_date current_time current_timestamp default deferrable delete distinct drop escape exists foreign group
having index insert intersect into isnull join limit nothing notnull null on order primary references returning select set table then
to transaction union unique update using values when where""".split())
SAFE_FIELDS = {"class": "class_name", "group": "group_name", "order": "order_no", "index": "index_no", "from": "from_place",
               "to": "to_place", "limit": "limit_value", "table": "table_name", "case": "case_name"}


def safe_field(name: Any) -> str:
    """The column / variable name for a field: "class" becomes class_name, "2fa" f_2fa, the others stay."""
    name = ident(name)
    if name in RESERVED:
        return SAFE_FIELDS.get(name, name + "_value")
    return "f_" + name if name[:1].isdigit() else name


def safe_table(name: Any) -> str:
    name = ident(name).replace("-", "_")
    return plural(name) if name in RESERVED else name


IDENTITY_FIELDS = {"id", "username", "user_name", "password", "password_hash", "hashed_password", "email",
                   "full_name", "name", "first_name", "last_name", "token", "role", "created_at", "user_id"}


def is_account_entity(table: Any, field_names: Any = ()) -> bool:
    """users / accounts are the sign-in table. members / customers are too, unless they carry record data
    (a gym's members with phone and plan, a CRM's customers with company and notes are records, 4 Dec)."""
    table = ident(table)
    if table in ("users", "user", "accounts"):
        return True
    if table not in AUTH_TABLES:
        return False
    names = {ident(f) for f in field_names or ()}
    return "password" in names or names <= IDENTITY_FIELDS


# Turkish words as field names spell them ("gunluk_ucret" is shown as "Günlük ücret")
_TR_SPELLING = {
    "yil": "yıl", "yili": "yılı", "gunluk": "günlük", "ucret": "ücret", "ucreti": "ücreti", "adi": "adı",
    "soyadi": "soyadı", "kullanici": "kullanıcı", "aciklama": "açıklama", "baslik": "başlık", "icerik": "içerik",
    "basligi": "başlığı", "baslangic": "başlangıç", "bitis": "bitiş", "dogum": "doğum", "yas": "yaş", "tur": "tür",
    "turu": "türü", "numarasi": "numarası", "sayisi": "sayısı", "sehir": "şehir", "ulke": "ülke", "ogrenci": "öğrenci",
    "ogretmen": "öğretmen", "urun": "ürün", "musteri": "müşteri", "calisan": "çalışan", "siparis": "sipariş",
    "odunc": "ödünç", "oncelik": "öncelik", "olusturma": "oluşturma", "guncelleme": "güncelleme", "sinif": "sınıf",
    "bolum": "bölüm", "agirlik": "ağırlık", "sure": "süre", "suresi": "süresi", "acik": "açık", "kapali": "kapalı",
    "tamamlandi": "tamamlandı", "aciklamasi": "açıklaması", "yayinevi": "yayınevi", "basim": "basım", "arac": "araç",
    "saglik": "sağlık", "maas": "maaş", "eposta": "e-posta", "alis": "alış", "satis": "satış", "cikis": "çıkış", "giris": "giriş", "toplanti": "toplantı", "katilimci": "katılımcı", "sifre": "şifre",
}


def turkish_label(name: Any) -> str:
    """"Günlük ücret" for gunluk_ucret."""
    text = " ".join(_TR_SPELLING.get(w, w) for w in str(name or "").replace("_", " ").split())
    return "İ" + text[1:] if text.startswith("i") else humanize(text)


def humanize(name: Any) -> str:
    text = str(name or "").replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def field_label(name: str, declared: Optional[str] = None) -> str:
    """Turkish label of a field: the planner's label, the dictionary, a linked table (book_id -> Kitap)."""
    if declared:
        return str(declared)
    key = ident(name)
    if key in FIELD_LABELS:
        return FIELD_LABELS[key]
    if key.endswith("_id") and key != "user_id":
        target = TABLE_LABELS.get(plural(key[:-3]))
        if target:
            return singular_tr(target)
    return turkish_label(key)


def table_label(table: str, declared: Optional[str] = None) -> str:
    return str(declared) if declared else TABLE_LABELS.get(ident(table), humanize(table))


def action_label(verb: Optional[str], role: Optional[str] = None) -> str:
    """Button text of an endpoint (POST /books/{id}/borrow -> "Ödünç al")."""
    v = ident(verb or "") if verb else ""
    if v in ACTION_LABELS:
        return ACTION_LABELS[v]
    stem = _verb_stem(v) if v else ""
    if stem in ACTION_LABELS:
        return ACTION_LABELS[stem]
    for key, label in ACTION_LABELS.items():
        if v.startswith(key + "_") or v.endswith("_" + key):
            return label
    return ROLE_LABELS.get(role or "", humanize(v) if v else "Gönder")


def undo_label(verb: Optional[str]) -> str:
    """Button text of an endpoint that takes a link back (DELETE /events/{id}/attend -> "Katılımı iptal et")."""
    v = ident(verb or "") if verb else ""
    for key in (v, _verb_stem(v) if v else ""):
        if key in UNDO_LABELS:
            return UNDO_LABELS[key]
    label = action_label(verb, "unlink")
    return label if label in UNDO_TEXTS else ROLE_LABELS["unlink"]


def short_title(text: Any, limit: int = 60) -> str:
    """
    6 Dec: the UI used the first 60 characters of the requirement as the project title, so the page header and
    the zip read "Etkinlik planlama: kullanıcılar kayıt olup giriş yapsın, etk". The title is the requirement's
    first clause (before ':', '.', ',', ';', ' - ' or a new line) when that is a name, otherwise its first
    words up to the limit, never cut inside a word.
    """
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    clause = re.split(r"\s*(?::|;|,|\.(?:\s|$)|\s[-–—]\s)\s*", text, maxsplit=1)[0].strip()
    if 3 <= len(clause) <= limit:
        text = clause
    elif len(text) > limit:
        cut = text[:limit + 1]
        text = cut[:cut.rfind(" ")] if " " in cut else text[:limit]
        text = text.rstrip(" ,;:-")
    return text[:1].upper() + text[1:]


def singular_label(label: str) -> str:
    return singular_tr(label)


def endpoint_label(model: "AppModel", ep: Dict[str, Any]) -> str:
    """Turkish text of the button / form / list of a classified endpoint (see AppModel.endpoints)."""
    role, table = ep.get("role"), ep.get("table")
    info = model.tables.get(table or "") or {}
    if role == "create":
        if info.get("is_link"):
            from_verb = next((v for v, t in VERB_TABLES.items() if t == table), None)
            if from_verb:
                return action_label(from_verb)
        return f"{singular_tr(info.get('label') or 'Kayıt')} ekle"
    if role in ("list", "search", "mine", "by_user"):
        return info.get("label") or humanize(table)
    if role == "link":
        return action_label(ep.get("verb") or singular(ep.get("link") or ""), "link")
    if role == "unlink":
        return undo_label(ep.get("verb"))
    if role in ("close", "close_via", "state"):
        return action_label(ep.get("verb"), role)
    if role == "nested":
        return (model.tables.get(ep.get("link") or "") or {}).get("label") or ROLE_LABELS["nested"]
    if role == "update":
        return "Güncelle"
    if role in ROLE_LABELS:
        return ROLE_LABELS[role]
    return str(ep.get("label") or "") or humanize(str(ep.get("path") or "").strip("/").replace("/", " "))


def singular_tr(label: str) -> str:
    """'Kitaplar' -> 'Kitap', 'Ödünç aldıklarım' -> unchanged (only a trailing -lar / -ler is dropped)."""
    words = label.split(" ")
    last = words[-1]
    for suffix in ("larım", "lerim", "ları", "leri", "lar", "ler"):
        if last.endswith(suffix) and len(last) > len(suffix) + 2:
            words[-1] = last[:-len(suffix)]
            return " ".join(words)
    return label


# 4 Dec: "movies" became "movy_id" in a planned contract
IRREGULAR_SINGULARS = {"movies": "movie", "cookies": "cookie", "calories": "calorie", "zombies": "zombie",
                       "species": "species", "series": "series", "news": "news", "people": "person",
                       "children": "child", "men": "man", "women": "woman", "statuses": "status",
                       "buses": "bus", "quizzes": "quiz", "analyses": "analysis", "data": "data",
                       "media": "media", "criteria": "criterion", "indices": "index", "matrices": "matrix",
                       "status": "status", "address": "address", "class": "class", "bonus": "bonus",
                       "campus": "campus", "virus": "virus"}


def singular(word: str) -> str:
    w = str(word or "").lower()
    head, sep, last = w.rpartition("_")
    if last in IRREGULAR_SINGULARS:
        return head + sep + IRREGULAR_SINGULARS[last]
    if w.endswith("sses"):
        return w[:-2]
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("xes", "zes", "ches", "shes")):
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def plural(word: str) -> str:
    w = str(word or "").lower()
    if w.endswith("y") and len(w) > 2 and w[-2] not in "aeiou":
        return w[:-1] + "ies"
    if w.endswith(("s", "x", "z", "ch", "sh")):
        return w + "es"
    return w + "s"


def is_param(segment: str) -> bool:
    return segment.startswith(("{", ":"))


def param_name(segment: str) -> str:
    return ident(segment.strip("{}:"))


REGISTER_SEGMENTS = ("register", "signup", "sign-up", "sign_up", "registration", "kayit", "kayit-ol", "uye-ol")
LOGIN_SEGMENTS = ("login", "log-in", "signin", "sign-in", "sign_in", "token", "session", "sessions", "giris", "giris-yap")


# 12 Dec: a Turkish document signs in with "parola" / "sifre"
PASSWORD_FIELDS = ("password", "parola", "sifre", "passwd", "pwd", "passcode")


def password_field(names) -> str:
    """The field of a sign-up / log-in body that holds the password ("password" when none is named)."""
    return next((ident(n) for n in names or [] if ident(n) in PASSWORD_FIELDS), "password")


def repeats_password(name: Any) -> bool:
    """password_confirm, confirm_password, parola_tekrar: the password typed a second time."""
    n = ident(name)
    return n not in PASSWORD_FIELDS and any(p in n for p in PASSWORD_FIELDS) and any(
        w in n for w in ("confirm", "repeat", "again", "tekrar", "onay", "2"))


def auth_paths(contract: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(sign-up path, log-in path) of the contract, or None when the app has no sign-in. The Master's own
    plans always use /register and /login; a written specification may call them /api/auth/signup (12 Dec)."""
    posts = [str(ep.get("path") or "").strip().rstrip("/") for ep in (contract or {}).get("endpoints") or []
             if isinstance(ep, dict) and str(ep.get("method") or "").strip().upper() == "POST"]
    if "/register" in posts and "/login" in posts:
        return "/register", "/login"
    if not (contract or {}).get("spec"):
        return None
    stated = (contract or {}).get("auth") or {}
    if stated.get("register") in posts and stated.get("login") in posts:
        return stated["register"], stated["login"]
    register = next((p for p in posts if "{" not in p and p.rsplit("/", 1)[-1].lower() in REGISTER_SEGMENTS), None)
    login = next((p for p in posts if p.rsplit("/", 1)[-1].lower() in LOGIN_SEGMENTS), None)
    return (register, login) if register and login else None


def is_auth_route(segments: List[str]) -> bool:
    """/register, /auth/login, /users/{id}/token; not /events/{id}/register, which signs up for an event (12 Dec)."""
    low = [s.lower() for s in segments]
    first = next((i for i, s in enumerate(low) if is_param(s)), len(low))
    plain = low[:first] if low and low[0] not in AUTH_TABLES + AUTH_SEGMENTS else [s for s in low if not is_param(s)]
    return any(s in AUTH_SEGMENTS for s in plain)


def route_key(method: str, path: str) -> Tuple[str, str]:
    """(METHOD, /path/{}) with parameter names removed, so /books/{id} and /books/{book_id} match."""
    parts = ["{}" if is_param(p) else p.lower() for p in str(path or "").strip().strip("/").split("/") if p]
    return str(method or "GET").upper(), "/" + "/".join(parts)


def sql_type(kind: Any) -> str:
    return SQL_TYPES.get(str(kind or "").strip().lower(), "TEXT")


def _verb_stem(verb: str) -> str:
    v = ident(verb).replace("-", "_")
    for suffix in ("ing", "ed", "s"):
        if v.endswith(suffix) and len(v) - len(suffix) >= 3 and v[:-len(suffix)] in VERB_TABLES:
            return v[:-len(suffix)]
    return v


def close_label(verb: str) -> Optional[str]:
    v = _verb_stem(verb)
    for key, label in CLOSE_VERBS.items():
        if v == key or v.startswith(key + "_") or v.endswith("_" + key):
            return label
    return None


def state_label(verb: str) -> str:
    v = _verb_stem(verb)
    for key, label in STATE_VERBS.items():
        if v == key or v.startswith(key + "_") or v.endswith("_" + key) or v.startswith(key):
            return label
    return v.replace("_", " ")


def _contains_any(text: str, words) -> bool:
    return any(w in text for w in words)


class AppModel:
    """Tables and endpoint roles of one contract (see module docstring). Use build_app_model()."""

    def __init__(self, contract: Optional[Dict[str, Any]]):
        contract = contract if isinstance(contract, dict) else {}
        self.contract = contract
        self.tables: Dict[str, Dict[str, Any]] = {}
        self.endpoints: List[Dict[str, Any]] = []
        for entity in contract.get("entities") or []:
            if isinstance(entity, dict):
                self._add_entity(entity)
        raw_endpoints = [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)
                         and str(ep.get("path") or "").startswith("/")]
        self.auth_paths = auth_paths({"endpoints": raw_endpoints, "spec": contract.get("spec"),
                                      "auth": contract.get("auth")})
        self.auth = self.auth_paths is not None
        self._imply_tables(raw_endpoints)
        self._link_tables()
        # Links first: "return" can only find the loans table once "borrow" made sure it exists
        order = sorted(range(len(raw_endpoints)), key=lambda i: bool(close_label(
            str(raw_endpoints[i].get("path") or "").rstrip("/").rsplit("/", 1)[-1])))
        classified = {i: self._classify(raw_endpoints[i]) for i in order}
        self.endpoints = [classified[i] for i in range(len(raw_endpoints))]
        self._link_tables()  # tables implied by endpoints (POST /books/{id}/borrow without a loans entity)
        for raw, ep in zip(raw_endpoints, self.endpoints):  # GET /posts/{id} shows the post with its "comments"
            if ep["role"] == "get" and raw.get("children"):
                inside = [(key, self.resolve_table(key)) for key in raw["children"]]
                ep["children"] = [(key, t, self.fk_for(t, ep["table"])) for key, t in inside if t and self.fk_for(t, ep["table"])]
        self._finish_tables()

    # ------------------------------------------------------------------ tables
    def _add_entity(self, entity: Dict[str, Any], implied: bool = False) -> Optional[Dict[str, Any]]:
        table = safe_table(entity.get("table") or entity.get("name"))
        names = [f.get("name") if isinstance(f, dict) else f for f in entity.get("fields") or []]
        if not table or (table in AUTH_TABLES and (implied or is_account_entity(table, names))):
            return None
        info = self.tables.get(table)
        if info is None:
            info = self.tables[table] = {
                "table": table, "name": str(entity.get("name") or table), "label": str(entity.get("label") or ""),
                "fields": {}, "labels": {}, "visibility": None, "links": {}, "implied": implied,
                "declared_visibility": None,
            }
        for field in entity.get("fields") or []:
            name = ident(field.get("name") if isinstance(field, dict) else field)
            if name in ("id", ""):
                continue
            kind = field.get("type") if isinstance(field, dict) else ""
            info["fields"].setdefault(name, sql_type(kind) if name != "user_id" else "INTEGER")
            if isinstance(field, dict) and field.get("label"):
                info["labels"].setdefault(name, str(field["label"]))
        vis = str(entity.get("visibility") or "").strip().lower()
        if vis in ("shared", "public", "everyone", "all", "herkes", "ortak"):
            info["declared_visibility"] = "shared"
        elif vis in ("private", "own", "user", "personal", "owner", "kişisel", "kisisel", "özel", "ozel"):
            info["declared_visibility"] = "private"
        return info

    def _imply_tables(self, endpoints: List[Dict[str, Any]]):
        """A collection the endpoints use but no entity declares (POST /dishes, GET /dishes) becomes a table."""
        fields: Dict[str, List[str]] = {}
        records: set = set()  # only collections something is stored in (not GET /stats)
        created: set = set()
        for ep in endpoints:
            segs = [s.lower() for s in str(ep.get("path") or "").strip("/").split("/") if s]
            while segs and segs[0] in PREFIX_SEGMENTS:
                segs = segs[1:]
            if (not segs or is_param(segs[0]) or segs[0] in ("health", "users", "user", "profile") + MINE_SEGMENTS
                    + SEARCH_SEGMENTS or is_auth_route(segs)
                    or str(ep.get("path") or "").rstrip("/") in (self.auth_paths or ()) or self.resolve_table(segs[0])):
                continue
            if len(segs) == 1 or is_param(segs[1]):
                table = safe_table(segs[0])
                names = fields.setdefault(table, [])
                if len(segs) > 1 or str(ep.get("method") or "").upper() == "POST":
                    records.add(table)
                if len(segs) == 1 and str(ep.get("method") or "").upper() == "POST":
                    created.add(table)
                if len(segs) == 1:
                    names += [ident(f) for f in ep.get("request") or [] if isinstance(f, str)
                              and ident(f) not in names and ident(f) not in QUERY_FIELDS]
        for table, names in fields.items():
            if table not in records:
                continue
            # POST /dishes without fields still stores a name; /loans/{id}/return alone says nothing about fields
            default = [{"name": "name", "type": "text"}] if table in created else []
            self._add_entity({"name": table, "table": table,
                              "fields": [{"name": n, "type": "integer" if n.endswith("_id") else "text"}
                                         for n in names] or default}, implied=True)

    def resolve_table(self, segment: str) -> Optional[str]:
        seg = ident(segment).replace("-", "_")
        if not seg:
            return None
        if seg in self.tables:
            return seg
        for table, info in self.tables.items():
            names = {table, singular(table), ident(info["name"]), plural(ident(info["name"])), table.replace("_", "")}
            if re.search(r"...(?:lar|ler)$", table):  # "kitap_id" is about the table "kitaplar"
                names.add(table[:-3])
            if seg in names or singular(seg) in names or seg.replace("_", "") in names:
                return table
        return None

    def _fk_target(self, field: str) -> Optional[str]:
        if not field.endswith("_id") or field == "user_id":
            return None
        stem = field[:-3]
        target = self.resolve_table(stem)
        return target

    def _link_tables(self):
        for table, info in self.tables.items():
            for field in info["fields"]:
                target = self._fk_target(field)
                if target and target != table:
                    info["links"][field] = target

    def links_to(self, target: str) -> List[str]:
        """Tables that hold a link field pointing at target (loans -> books)."""
        return [t for t, info in self.tables.items() if target in info["links"].values()]

    def fk_for(self, link_table: str, target: str) -> Optional[str]:
        for field, tgt in (self.tables.get(link_table) or {}).get("links", {}).items():
            if tgt == target:
                return field
        return None

    def _fk_name(self, target: str) -> str:
        """The link column to a table: as the document writes it ("kitap_id"), else "book_id"."""
        for ep in self.contract.get("endpoints") or [] if self.contract.get("spec") else []:
            for name in list((ep or {}).get("example") or {}) + [r for r in (ep or {}).get("request") or [] if isinstance(r, str)]:
                if self._fk_target(ident(name)) == target:
                    return ident(name)
        return f"{singular(target)}_id"

    def _finish_tables(self):
        # 11 Dec: a written specification without login gets exactly its columns (no owner column)
        owners = self.auth or not self.contract.get("spec")
        for table, info in self.tables.items():
            if owners:
                info["fields"].setdefault("user_id", "INTEGER")
            info["is_link"] = bool(info["links"])
            words = " ".join([table, info["name"].lower()] + [ep.get("verb") or "" for ep in self.endpoints
                                                                if table in (ep.get("table"), ep.get("link"))])
            info["held_label"] = next((label for word, label in HELD_LABELS if word in words), "kullanımda")
            # 12 Dec: with start and end dates the car is free again outside the period; the dates decide (guards)
            # the dates decide, or the number of copies: two copies can be out at once
            by_dates = any(g.get("kind") in ("overlap", "stock") and g.get("table") == table for g in self.contract.get("guards") or [])
            info["exclusive"] = info["is_link"] and not by_dates and _contains_any(words, EXCLUSIVE_WORDS)
            info["lends"] = info["is_link"] and _contains_any(words, EXCLUSIVE_WORDS)
            info["membership"] = info["is_link"] and not info["exclusive"] and _contains_any(words, MEMBERSHIP_WORDS)
            if info["declared_visibility"]:
                info["visibility"] = info["declared_visibility"]
            elif info["is_link"]:
                info["visibility"] = "shared" if table in PUBLIC_LINK_TABLES else "private"
            else:
                info["visibility"] = "private" if table in PRIVATE_TABLES else "shared"
            info["main"] = self._main_field(info, self._stated_order(table) if self.contract.get("spec") else None)
            info["label"] = table_label(table, info["label"] or None)
            info["labels"] = {f: field_label(f, info["labels"].get(f)) for f in info["fields"]}
        for table, info in self.tables.items():
            # A thing other users borrow / join / review is everyone's, even when the planner called it private
            # (books in a library). A plain child table (a user's tasks under their projects) does not count.
            social = [lt for lt in self.links_to(table) if self.tables[lt]["exclusive"]
                      or self.tables[lt]["membership"] or lt in PUBLIC_LINK_TABLES]
            if social and info["visibility"] == "private" and table not in PRIVATE_TABLES:
                info["visibility"] = "shared"
        for table, info in self.tables.items():
            state = next((f for f in info["fields"] if f in STATE_FIELD_NAMES), None)
            # a review / comment is never returned or cancelled: no state column for public link tables
            # and a document's plain child records (a student's grades) get only the columns it names
            plain = self.contract.get("spec") and not info["exclusive"] and not info["membership"]
            needs_state = (info["is_link"] and table not in PUBLIC_LINK_TABLES and not plain) or any(
                ep.get("role") in ("state", "close") and ep.get("table") == table and not self._flags_set(ep)
                for ep in self.endpoints)
            english = self.contract.get("spec") and self.contract.get("lang") == "en"
            info["state_field"] = state or (("status" if english else STATE_FIELD) if needs_state else None)
            if info["state_field"]:
                info["fields"].setdefault(info["state_field"], "TEXT")
                info["labels"].setdefault(info["state_field"], "Status" if english else "Durum")

    def _flags_set(self, ep: Dict[str, Any]) -> List[str]:
        """The yes / no fields a document's answer shows as true after this action ({"done": true}): they hold
        the state, so no status column is added next to them."""
        if not self.contract.get("spec") or ep.get("role") != "state":
            return []
        key = route_key(ep["method"], ep["path"])
        raw = next((e for e in self.contract.get("endpoints") or [] if isinstance(e, dict)
                    and route_key(e.get("method"), e.get("path")) == key), {})
        return [ident(k) for k, v in (raw.get("example") or {}).items() if v is True]

    def _stated_order(self, table: str) -> List[str]:
        """The document's fields of the add request, the one its "... is required" message names first."""
        for ep in self.contract.get("endpoints") or []:
            path = str((ep or {}).get("path") or "").rstrip("/")
            if not isinstance(ep, dict) or str(ep.get("method") or "").upper() != "POST" or "{" in path:
                continue
            if self.resolve_table(path.rsplit("/", 1)[-1]) != table:
                continue
            fields = [ident(f) for f in ep.get("request") or [] if isinstance(f, str)]
            said = " ".join(str(m.get("message")) for m in ep.get("messages") or [] if isinstance(m, dict)
                            and m.get("kind") == "empty").lower()
            named = [f for f in fields if f.replace("_", " ") in said]
            return named[:1] + [f for f in fields if f not in named[:1]]
        return []

    @staticmethod
    def _main_field(info: Dict[str, Any], stated: Optional[List[str]] = None) -> Optional[str]:
        fields = [f for f in info["fields"] if f != "user_id" and f not in info["links"]]
        if stated:  # 12 Dec: {"book", "rating", "comment"}: the record is named by "book", not its comment
            for name in MAIN_FIELD_NAMES[:MAIN_FIELD_NAMES.index("headline") + 1]:
                if name in fields:
                    return name
            for name in stated:
                if name in fields and info["fields"][name] == "TEXT" and name not in STATE_FIELD_NAMES:
                    return name
        for name in MAIN_FIELD_NAMES:
            if name in fields:
                return name
        text = [f for f in fields if info["fields"][f] == "TEXT" and f not in STATE_FIELD_NAMES]
        return (text or fields or [None])[0]

    def _implied_link(self, target: str, verb: str, request: List[str]) -> str:
        table = VERB_TABLES.get(_verb_stem(verb)) or f"{singular(target)}_{ident(verb)}s"
        fk = self._fk_name(target)
        if table in self.tables:  # e.g. "orders" exists but has no product_id yet
            self.tables[table]["fields"].setdefault(fk, "INTEGER")
            self.tables[table]["links"][fk] = target
            return table
        fields = [{"name": fk, "type": "integer"}] + [{"name": f, "type": "text"} for f in request if f != fk]
        info = self._add_entity({"name": table.title(), "table": table, "fields": fields}, implied=True)
        info["links"][fk] = target
        return table

    def choose_link(self, target: str, verb: str, request: List[str]) -> Optional[str]:
        candidates = self.links_to(target)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        stem = _verb_stem(verb)
        mapped = VERB_TABLES.get(stem)

        def score(table):
            s = 0
            if mapped == table:
                s += 4
            if stem and (stem in table or singular(table) in stem):
                s += 3
            s += sum(1 for f in request if f in self.tables[table]["fields"])
            return s
        return max(candidates, key=score)

    # ------------------------------------------------------------------ endpoints
    def _classify(self, ep: Dict[str, Any]) -> Dict[str, Any]:
        method = str(ep.get("method") or "GET").strip().upper()
        path = str(ep.get("path") or "/").strip()
        request = [ident(f) for f in ep.get("request") or [] if isinstance(f, str) and ident(f)]
        segs = [s for s in path.strip("/").split("/") if s]
        params = [param_name(s) for s in segs if is_param(s)]
        out = {"method": method, "path": path, "request": request, "params": params, "role": "other",
               "table": None, "verb": None, "label": str(ep.get("label") or ep.get("description") or "")}
        low = [s.lower() for s in segs]
        while low and low[0] in PREFIX_SEGMENTS:
            low, segs = low[1:], segs[1:]
        if not low:
            out["role"] = "skip"
            return out
        if low[-1] in ("me", "profile") and (low[0] in AUTH_SEGMENTS or low[0] in ("me", "users", "user", "profile")):
            out["role"] = "me"
            return out
        if path.rstrip("/") in (self.auth_paths or ()):
            out["role"] = "auth"
            return out
        if low[-1] in ("logout", "log-out", "signout", "sign-out", "cikis"):
            out["role"] = "logout"
            return out
        if low[0] == "health" or is_auth_route(low):
            out["role"] = "skip" if low[0] == "health" else "auth"
            return out
        if low in (["me"], ["users", "me"], ["user", "me"], ["profile"]):
            out["role"] = "me"
            return out
        if low[0] in MINE_SEGMENTS and len(low) > 1:
            table = self.resolve_table(low[1])
            if table:
                out.update(role="mine" if method == "GET" else "create", table=table)
                return out
        if low[0] in ("users", "user") and len(low) >= 3 and is_param(low[1]):
            table = self.resolve_table(low[2])
            if table and method == "GET":
                out.update(role="by_user", table=table)
                return out
        table = self.resolve_table(low[0])
        if table is None:
            return self._unknown_base(out, method, request)
        out["table"] = table
        rest, rest_raw = low[1:], segs[1:]
        if not rest:
            out["role"] = {"GET": "list", "POST": "create"}.get(method, "other")
            if out["role"] == "list" and any(f in QUERY_FIELDS for f in request):
                out["role"] = "search"
            return out
        if not is_param(rest[0]):
            if rest[0] in MINE_SEGMENTS:
                out["role"] = "mine" if method == "GET" else "create"
            elif rest[0] in SEARCH_SEGMENTS:
                out["role"] = "search" if method == "GET" else "other"
            elif method == "GET" and rest[0] in ("random", "rastgele") and self.contract.get("spec"):
                out["role"] = "random"
            else:
                sub = self.resolve_table(rest[0])
                if sub and method == "GET":
                    out.update(role="list", table=sub)
                elif method == "GET":
                    out["role"] = "list"
                elif method == "POST":
                    out["role"] = "create"
            return out
        # /table/{id}...
        if len(rest) == 1:
            out["role"] = {"GET": "get", "PUT": "update", "PATCH": "update", "POST": "update",
                           "DELETE": "delete"}.get(method, "other")
            return out
        sub_raw = rest_raw[1]
        sub = rest[1]
        sub_table = self.resolve_table(sub) if not is_param(sub) else None
        if sub_table and sub_table != table:
            fk = self.fk_for(sub_table, table)
            if method == "GET":
                out.update(role="nested", link=sub_table, fk=fk or self._fk_name(table), target=table)
                if not fk:
                    self.tables[sub_table]["fields"].setdefault(self._fk_name(table), "INTEGER")
                    self.tables[sub_table]["links"][self._fk_name(table)] = table
            elif method == "DELETE":
                out.update(role="unlink", link=sub_table, fk=fk or self._fk_name(table), target=table)
            else:
                if not fk:
                    fk = self._fk_name(table)
                    self.tables[sub_table]["fields"].setdefault(fk, "INTEGER")
                    self.tables[sub_table]["links"][fk] = table
                out.update(role="link", link=sub_table, fk=fk, target=table, verb=sub)
            return out
        verb = ident(sub_raw).replace("-", "_")
        out["verb"] = verb
        if self.contract.get("spec") and method != "GET":  # 12 Dec: what the document's own fields say
            fields = self.tables[table]["fields"]
            if method in ("PUT", "PATCH", "POST") and verb in fields and request and all(f in fields for f in request):
                out["role"] = "update"  # PUT /orders/{id}/status {"status": "served"}
                return out
            lists = self._list_fields(table)
            tally = next((n for n in (f"{verb}s", verb, f"{verb}_counts") if n in lists), None)
            choices = next((x for x in lists if x != tally and len(request) == 1
                            and request[0].startswith(singular(x))), None)
            if tally and choices and method != "DELETE":  # POST /polls/{id}/vote {"option": "Tea"}
                out.update(role="tally", field=tally, choices=choices, by=request[0])
                return out
            if any(w in verb for w in ("toggle", "flip", "switch")) and not request:
                out["role"] = "toggle"
                return out
            counter = self._counter(verb, fields)
            if counter and not request:
                out.update(role="bump", field=counter, step=-1 if method == "DELETE" else 1)
                return out
        if method == "GET":
            out["role"] = "get"
            return out
        closing = close_label(verb)
        info = self.tables[table]
        if closing:
            if info["links"]:
                out["role"] = "close"
            else:
                link = self.choose_link(table, verb, request)
                if link:
                    out.update(role="close_via", link=link, fk=self.fk_for(link, table), target=table)
                elif method == "DELETE":
                    out["role"] = "delete"
                else:
                    out["role"] = "state"
            return out
        if method == "DELETE":
            link = self.choose_link(table, verb, request)
            if link:
                out.update(role="unlink", link=link, fk=self.fk_for(link, table), target=table)
            else:
                out["role"] = "delete"
            return out
        if _verb_stem(verb) in STATE_VERBS or any(verb.startswith(k) for k in STATE_VERBS):
            out["role"] = "state"
            return out
        if info["links"] and not self.links_to(table):
            out["role"] = "state"  # POST /orders/{id}/pay on a link table
            return out
        link = self.choose_link(table, verb, request) or self._implied_link(table, verb, request)
        out.update(role="link", link=link, fk=self.fk_for(link, table), target=table)
        return out

    def _list_fields(self, table: str) -> List[str]:
        return [ident(f.get("name")) for e in self.contract.get("entities") or [] if isinstance(e, dict)
                and ident(e.get("table") or e.get("name")) == table for f in e.get("fields") or []
                if isinstance(f, dict) and str(f.get("type") or "").lower() == "list"]

    @staticmethod
    def _counter(verb: str, fields: Dict[str, str]) -> Optional[str]:
        """"likes" for POST /quotes/{id}/like: the number this action raises by one."""
        stem = verb[2:] if verb.startswith("up") and len(verb) > 4 else verb
        names = [n for v in (verb, stem, re.sub(r"^(?:add|increment|increase)_", "", verb))
                 for n in (f"{v}s", f"{v}_count", f"{v}s_count", f"{v}_sayisi", f"{v}i", f"{v}i_sayisi", v)]
        return next((n for n in names if fields.get(n) == "INTEGER"), None)

    def _unknown_base(self, out: Dict[str, Any], method: str, request: List[str]) -> Dict[str, Any]:
        if method == "GET":
            out["role"] = "summary"
            return out
        for table, info in self.tables.items():  # POST /borrow {book_id}: a link table with that field
            if any(f in info["links"] for f in request) or any(self._fk_target(f) and f in info["fields"]
                                                                for f in request):
                out.update(role="create", table=table)
                return out
        best = max(self.tables, key=lambda t: sum(1 for f in request if f in self.tables[t]["fields"]), default=None)
        if best and any(f in self.tables[best]["fields"] for f in request):
            out.update(role="create", table=best)
        else:
            out["role"] = "summary"
        return out

    # ------------------------------------------------------------------ views
    def say(self, state: Any) -> str:
        """A state value in the contract's language ("iade edildi" -> "returned" in an English specification)."""
        english = self.contract.get("spec") and self.contract.get("lang") == "en"
        return EN_VALUES.get(str(state), str(state)) if english else str(state)

    def endpoint(self, method: str, path: str) -> Optional[Dict[str, Any]]:
        key = route_key(method, path)
        return next((ep for ep in self.endpoints if route_key(ep["method"], ep["path"]) == key), None)

    def shared_tables(self) -> List[str]:
        return [t for t, i in self.tables.items() if i["visibility"] == "shared"]

    def private_tables(self) -> List[str]:
        return [t for t, i in self.tables.items() if i["visibility"] == "private"]

    def runtime(self) -> Dict[str, Any]:
        """What the generated backend needs at run time (embedded as MASTER_APP)."""
        tables = {}
        for t, i in self.tables.items():
            tables[t] = {"label": i["label"] or i["name"], "fields": dict(i["fields"]), "main": i["main"],
                         "visibility": i["visibility"], "links": dict(i["links"]), "exclusive": i["exclusive"], "lends": i.get("lends", False),
                         "membership": i["membership"], "state": i["state_field"], "held": i["held_label"]}
        return {"auth": self.auth, "tables": tables}

    def to_dict(self) -> Dict[str, Any]:
        return {"auth": self.auth, "auth_paths": list(self.auth_paths or ()), "tables": self.runtime()["tables"],
                "endpoints": [{k: v for k, v in ep.items()} for ep in self.endpoints]}

    def hint(self, ep: Dict[str, Any]) -> str:
        """One line for the endpoint's stub, saying what it must do (the Backend model reads it)."""
        role, table = ep.get("role"), ep.get("table")
        info = self.tables.get(table or "") or {}
        vis = info.get("visibility")
        if not self.auth:  # no sign-in (a game's scores, a converter's history): nothing is per user
            if role in ("list", "mine"):
                return f"return every row of {table} (there is no login: do not call current_user)"
            if role == "create":
                return f"insert into {table}; return the stored row (with id); there is no login"
        if role == "toggle":
            return f"flip the true / false value of this {singular(table)} and return the updated row"
        if role == "tally":
            return (f"add one to the number in {table}.{ep.get('field')} at the position of the chosen value of "
                    f"{ep.get('choices')} (400 when it is not one of them) and return the updated row")
        if role == "random":
            return f"return ONE random row of {table} (ORDER BY RANDOM() LIMIT 1), 404 when there is none"
        if role == "bump":
            return f"change {table}.{ep.get('field')} of this row by {ep.get('step', 1)} and return the updated row"
        if role == "list":
            return (f"return every row of {table} to every logged-in user (shared table: do NOT filter by user_id)"
                    if vis == "shared" else f"return only the logged-in user's rows of {table} (WHERE user_id = ?)")
        if role == "search":
            return f"rows of {table} whose text fields contain the query (LIKE '%' || ? || '%')"
        if role == "mine":
            return f"rows of {table} WHERE user_id = the logged-in user's id"
        if role == "create":
            return f"insert into {table} with user_id = the logged-in user's id; return the stored row (with id)"
        if role == "get":
            return f"the {singular(table or '')} with this id, or 404"
        if role == "update":
            return f"update the {singular(table or '')} with this id (only its owner), return the row"
        if role == "delete":
            return f"delete the {singular(table or '')} with this id (only its owner)"
        if role == "link":
            link = ep.get("link")
            extra = (f"; 409 if the {singular(table or '')} already has an active {singular(link)} by anyone"
                     if self.tables.get(link, {}).get("exclusive") else "")
            return (f"insert into {link} ({ep.get('fk')} = the path id, user_id = the logged-in user's id, "
                    f"{STATE_FIELD if not self.tables.get(link, {}).get('state_field') else self.tables[link]['state_field']}"
                    f" = '{self.say(ACTIVE_STATE)}'){extra}; any user may do this on any {singular(table or '')}")
        if role == "close":
            state = info.get("state_field") or STATE_FIELD
            verb = _verb_stem(ep.get("verb") or "")
            stems = VERB_FIELD_STEMS.get(verb) or (verb[:5],)
            dated = [f for f in info.get("fields") or {} if f != state and any(s in f for s in stems)
                     and (any(d in f for d in ("date", "tarih", "time", "zaman")) or f.endswith("_at"))]
            dates = (f", {dated[0]} = today" if dated else "")
            return (f"UPDATE this {singular(table or '')} (do not insert a new row): {state} = "
                    f"'{self.say(close_label(ep.get('verb') or '') or 'kapandı')}'{dates}; do not change any other field "
                    f"(keep its own date/time as it is); only its owner")
        if role == "close_via":
            return (f"find the logged-in user's active row in {ep.get('link')} for this id and UPDATE it "
                    f"({self.tables.get(ep.get('link'), {}).get('state_field') or STATE_FIELD} = "
                    f"'{self.say(close_label(ep.get('verb') or ''))}'), do not insert")
        if role == "state":
            return f"UPDATE this {singular(table or '')}: set its state to '{self.say(state_label(ep.get('verb') or ''))}'"
        if role == "nested":
            return f"rows of {ep.get('link')} WHERE {ep.get('fk')} = the path id"
        if role == "unlink":
            return f"delete the logged-in user's row in {ep.get('link')} for this id"
        return ""


def build_app_model(contract: Optional[Dict[str, Any]]) -> AppModel:
    return AppModel(contract)
