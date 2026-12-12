"""
Synthetic requirement documents for test_spec_hardening (12 Dec): the same kind of specification the instructor may
hand in, written in different ways (tables, base URL, own sign-in fields, Turkish keys, rules in plain sentences).
"""

ENDPOINT_TABLE = '''# Inventory Tracker
A small web app to track products. No login.
## Data
Product: id, name (required, max 80 characters), quantity (integer, 0 or more), category.
## API
| Method | Path | Description | Success |
|---|---|---|---|
| POST | /api/products | Add a product | 201 |
| GET | /api/products | List products, sorted by name | 200 |
| GET | /api/products/{id} | One product | 200 |
| PUT | /api/products/{id} | Update a product | 200 |
| DELETE | /api/products/{id} | Delete a product | 204 |
Errors: 400 {"error": "Name is required."}, 404 {"error": "Product not found."}
'''

BASE_URL = '''Movie Notes API specification
Base URL: /api/v1
No authentication.
Endpoints:
POST /movies - body {"title": "Alien", "year": 1979}. Returns 201.
GET /movies - returns 200 and a list.
DELETE /movies/{id} - returns 204, or 404 if the movie does not exist.
'''

RATING_RULES = '''Book Review Board
1. Overview. Visitors add reviews. There are no user accounts.
2. API
2.1 POST /api/reviews
Request body: { "book": "Dune", "rating": 5, "comment": "Great" }
Saved 201 Created { "id": 1, "book": "Dune", "rating": 5, "comment": "Great" }
Empty book 400 Bad Request { "error": "Book is required." }
Invalid rating 400 Bad Request { "error": "Rating must be between 1 and 5." }
2.2 GET /api/reviews
200 OK { "count": 1, "reviews": [ { "id": 1, "book": "Dune", "rating": 5, "comment": "Great" } ] }
3. Rules
BR-1 Rating must be an integer between 1 and 5.
BR-2 A comment may be empty.
'''

EMAIL_SIGN_IN = '''Personal Expense Tracker - Requirements
Users must sign up and log in. Each user sees only their own expenses.
POST /api/auth/register
Request body: { "email": "a@b.com", "password": "secret1" }
201 Created { "id": 1, "email": "a@b.com" }
Email already used 409 Conflict { "error": "Email is already registered." }
POST /api/auth/login
Request body: { "email": "a@b.com", "password": "secret1" }
200 OK { "token": "abc" }
Wrong password 401 Unauthorized { "error": "Invalid email or password." }
POST /api/expenses
Request body: { "title": "Lunch", "amount": 12.5, "date": "2026-12-10" }
201 Created { "id": 1, "title": "Lunch", "amount": 12.5, "date": "2026-12-10" }
Negative amount 400 Bad Request { "error": "Amount must be positive." }
GET /api/expenses
200 OK { "expenses": [ { "id": 1, "title": "Lunch", "amount": 12.5, "date": "2026-12-10" } ], "total": 12.5 }
DELETE /api/expenses/{id}
204 No Content
'''

FILTER_AND_STATS = '''Task Board Specification. No login required.
POST /tasks
Request: { "title": "Write report", "priority": "high" }
Response 201: { "id": 1, "title": "Write report", "priority": "high", "status": "todo" }
Missing title -> 422 { "detail": "Title is required" }
GET /tasks?status=todo
Response 200: [ { "id": 1, "title": "Write report", "priority": "high", "status": "todo" } ]
PATCH /tasks/{id}
Request: { "status": "done" }
Response 200: { "id": 1, "title": "Write report", "priority": "high", "status": "done" }
Unknown task -> 404 { "detail": "Task not found" }
DELETE /tasks/{id}
Response 200: { "message": "Task deleted" }
GET /tasks/stats
Response 200: { "total": 3, "done": 1, "todo": 2 }
'''

CLINIC = '''Clinic Management System. No authentication.
POST /api/doctors
Request body: { "name": "Dr. Kaya", "speciality": "Cardiology" }
201 Created { "id": 1, "name": "Dr. Kaya", "speciality": "Cardiology" }
GET /api/doctors
200 OK [ { "id": 1, "name": "Dr. Kaya", "speciality": "Cardiology" } ]
PUT /api/doctors/{id}
Request body: { "name": "Dr. Kaya", "speciality": "Surgery" }
200 OK
DELETE /api/doctors/{id}
204 No Content
POST /api/patients
Request body: { "name": "Ali", "phone": "555" }
201 Created { "id": 1, "name": "Ali", "phone": "555" }
GET /api/patients?search=<text>
200 OK [ { "id": 1, "name": "Ali", "phone": "555" } ]
GET /api/patients/{id}
200 OK { "id": 1, "name": "Ali", "phone": "555" }
DELETE /api/patients/{id}
204 No Content
POST /api/rooms
Request body: { "number": "101" }
201 Created { "id": 1, "number": "101" }
GET /api/rooms
200 OK [ { "id": 1, "number": "101" } ]
POST /api/appointments
Request body: { "doctor_id": 1, "patient_id": 1, "room_id": 1, "date": "2026-12-20", "time": "10:00" }
201 Created { "id": 1, "doctor_id": 1, "patient_id": 1, "room_id": 1, "date": "2026-12-20", "time": "10:00", "status": "scheduled" }
Unknown doctor 404 Not Found { "error": "Doctor not found." }
Same doctor at the same time 409 Conflict { "error": "The doctor already has an appointment at this time." }
GET /api/appointments
200 OK [ { "id": 1, "doctor_id": 1, "patient_id": 1, "room_id": 1, "date": "2026-12-20", "time": "10:00", "status": "scheduled" } ]
GET /api/doctors/{id}/appointments
200 OK [ { "id": 1, "doctor_id": 1, "patient_id": 1, "room_id": 1, "date": "2026-12-20", "time": "10:00", "status": "scheduled" } ]
POST /api/appointments/{id}/cancel
200 OK { "id": 1, "doctor_id": 1, "patient_id": 1, "room_id": 1, "date": "2026-12-20", "time": "10:00", "status": "cancelled" }
'''

LIBRARY_LIMIT = '''Library Loans. Members must log in.
Base URL: http://localhost:8000/api
**POST** `/auth/signup` body { "name": "Ali", "email": "ali@x.com", "password": "12345678" } -> 201 { "message": "Account created." }
Password must be at least 8 characters.
**POST** `/auth/login` body { "email": "ali@x.com", "password": "12345678" } -> 200 { "access_token": "abc", "token_type": "bearer", "user": { "id": 1, "name": "Ali" } }
**GET** `/auth/me` -> 200 { "id": 1, "name": "Ali", "email": "ali@x.com" }
**POST** `/books` body { "title": "Dune", "author": "Herbert" } -> 201 { "success": true, "data": { "id": 1, "title": "Dune", "author": "Herbert" } }
Author is required: 400 { "success": false, "message": "Author is required." }
**GET** `/books?search=dune&page=1&limit=10` -> 200 { "success": true, "total": 1, "page": 1, "data": [ { "id": 1, "title": "Dune", "author": "Herbert" } ] }
**POST** `/books/{id}/borrow` -> 201
Already borrowed 409 { "success": false, "message": "This book is already borrowed." }
Too many loans 409 { "success": false, "message": "You cannot borrow more than 3 books." }
**POST** `/books/{id}/return` -> 200
**GET** `/loans` -> 200
**POST** `/auth/logout` -> 200 { "message": "Bye." }
A member can borrow at most 3 books at a time.
'''

TURKISH_RULES = '''Etkinlik Takip Uygulaması Gereksinimleri
Giriş yoktur.
POST /api/etkinlikler
İstek gövdesi: { "baslik": "Konser", "kapasite": 100, "tur": "müzik", "tarih": "2027-01-10" }
201 { "id": 1, "baslik": "Konser", "kapasite": 100, "tur": "müzik", "tarih": "2027-01-10", "aktif": true }
Boş başlık 400 { "hata": "Başlık zorunludur." }
Kapasite 1 ile 500 arasında olmalıdır.
Tür şunlardan biri olmalı: müzik, spor, tiyatro.
Geçmiş tarih seçilemez.
GET /api/etkinlikler
200 { "adet": 1, "etkinlikler": [ { "id": 1, "baslik": "Konser", "kapasite": 100, "tur": "müzik", "tarih": "2027-01-10", "aktif": true } ] }
DELETE /api/etkinlikler/{id}
200 { "mesaj": "Etkinlik silindi." }
Olmayan etkinlik 404 { "hata": "Etkinlik bulunamadı." }
'''

PUBLIC_LIST = '''# Blog API Specification
Users sign in with an e-mail address.
## POST /api/auth/register
Request: { "email": "a@b.com", "password": "secret1" }
201 { "id": 1, "email": "a@b.com" }
400 { "error": "Email is required." }
## POST /api/auth/login
Request: { "email": "a@b.com", "password": "secret1" }
200 { "token": "..." }
401 { "error": "Invalid credentials." }
## GET /api/posts
Authentication: not required
200 [ { "id": 1, "title": "Hello", "content": "Text" } ]
## POST /api/posts
Authentication: required
Request: { "title": "Hello", "content": "Text" }
201 { "id": 1, "title": "Hello", "content": "Text" }
401 { "error": "Authentication required." }
400 { "error": "Title is required." }
## DELETE /api/posts/{id}
Authentication: required
204
404 { "error": "Post not found." }
'''

SIGN_IN_WITHOUT_ADDRESS = '''Task Board Requirements
1. Users register with a username and password and log in. Passwords must be at least 6 characters long.
2. Each user sees only their own tasks.
3. GET /api/tasks returns 200 { "tasks": [ { "id": 1, "title": "Buy milk", "done": false } ] }
4. POST /api/tasks with { "title": "Buy milk" } returns 201 { "id": 1, "title": "Buy milk", "done": false }. An empty title returns 400 { "error": "Title is required." }.
5. PATCH /api/tasks/{id} with { "done": true } returns 200 { "id": 1, "title": "Buy milk", "done": true }.
6. DELETE /api/tasks/{id} returns 204. An unknown task returns 404 { "error": "Task not found." }.
'''

TURKISH_SIGN_IN = '''Kuaför Randevu Sistemi
Kullanıcılar e-posta ve parola ile kayıt olur ve giriş yapar.
Uç noktalar:
- POST /api/kayit : { "ad": "Ali", "eposta": "ali@x.com", "parola": "gizli123" } → 201 { "id": 1, "ad": "Ali", "eposta": "ali@x.com" }
- POST /api/giris : { "eposta": "ali@x.com", "parola": "gizli123" } → 200 { "token": "abc" } ; hatalı bilgide 401 { "hata": "E-posta veya parola hatalı." }
- POST /api/randevular : { "hizmet": "Saç kesimi", "tarih": "2027-01-05", "saat": "10:00" } → 201 { "id": 1, "hizmet": "Saç kesimi", "tarih": "2027-01-05", "saat": "10:00", "durum": "bekliyor" }
- GET /api/randevular → 200 [ { "id": 1, "hizmet": "Saç kesimi", "tarih": "2027-01-05", "saat": "10:00", "durum": "bekliyor" } ]
- POST /api/randevular/{id}/iptal → 200 { "id": 1, "hizmet": "Saç kesimi", "tarih": "2027-01-05", "saat": "10:00", "durum": "iptal" }
Kurallar:
Parola en az 6 karakter olmalıdır.
Geçmiş bir tarihe randevu alınamaz.
Hizmet boş olamaz: 400 { "hata": "Hizmet zorunludur." }
Bir kullanıcının aynı anda en fazla 2 aktif randevusu olabilir.
'''

FIELD_TABLE = '''Bookstore REST API
| Method | Endpoint | Description | Success | Errors |
|---|---|---|---|---|
| POST | /books | Create a book | 201 | 400 |
| GET | /books | List books, filter with ?genre= and ?min_price= | 200 | |
| GET | /books/{id} | Get one book | 200 | 404 |
| PUT | /books/{id} | Update a book | 200 | 400, 404 |
| DELETE | /books/{id} | Delete a book | 204 | 404 |
Book fields:
| Field | Type | Rules |
|---|---|---|
| title | string | required, max 100 characters |
| author | string | required |
| price | number | required, must be greater than 0 |
| genre | string | one of: fiction, science, history |
| isbn | string | unique |
Errors are returned as {"error": "message"}.
No authentication is needed.
'''

PASSWORD_TWICE = '''Recipe Box API
Every user can see only their own recipes.
POST /api/v1/users/register
Body: { "username": "ali", "password": "secret12", "password_confirm": "secret12" }
201 { "message": "User registered successfully" }
400 { "detail": "Passwords do not match." }
409 { "detail": "Username already taken." }
POST /api/v1/users/login
Body: { "username": "ali", "password": "secret12" }
200 { "access_token": "xxx", "token_type": "bearer" }
401 { "detail": "Incorrect username or password." }
GET /api/v1/recipes
Query parameters: search, page
200 { "items": [ { "id": 1, "name": "Soup", "minutes": 20, "vegan": true, "tags": ["hot", "easy"] } ], "total": 1 }
POST /api/v1/recipes
Body: { "name": "Soup", "minutes": 20, "vegan": true, "tags": ["hot", "easy"] }
201 { "id": 1, "name": "Soup", "minutes": 20, "vegan": true, "tags": ["hot", "easy"] }
400 { "detail": "Name is required." }
Minutes must be between 1 and 600.
GET /api/v1/recipes/{id}
200 { "id": 1, "name": "Soup", "minutes": 20, "vegan": true, "tags": ["hot", "easy"] }
404 { "detail": "Recipe not found." }
'''

OPENAPI_FILE = '''openapi: 3.0.0
info:
  title: Contact Book
paths:
  /api/contacts:
    get:
      summary: List contacts
      responses:
        '200':
          description: array of contacts
    post:
      summary: Create a contact
      requestBody:
        content:
          application/json:
            example: { "name": "Ayse", "phone": "05551234567", "email": "ayse@x.com" }
      responses:
        '201':
          description: { "id": 1, "name": "Ayse", "phone": "05551234567", "email": "ayse@x.com" }
        '400':
          description: { "error": "Name is required." }
  /api/contacts/{id}:
    delete:
      summary: Delete a contact
      responses:
        '204':
          description: deleted
        '404':
          description: { "error": "Contact not found." }
'''

STUDENT_GRADES = '''Student Grades Service (no login)
Endpoint: /api/students
Method: POST
Request: { "name": "Ali", "number": "101" }
Response (201): { "id": 1, "name": "Ali", "number": "101" }
Response (409): { "error": "Student number already exists." }
Endpoint: /api/students
Method: GET
Response (200): [ { "id": 1, "name": "Ali", "number": "101" } ]
Endpoint: /api/students/{id}/grades
Method: POST
Request: { "course": "Math", "score": 85 }
Response (201): { "id": 1, "student_id": 1, "course": "Math", "score": 85 }
Response (400): { "error": "Score must be between 0 and 100." }
Response (404): { "error": "Student not found." }
Endpoint: /api/students/{id}/grades
Method: GET
Response (200): [ { "id": 1, "student_id": 1, "course": "Math", "score": 85 } ]
Endpoint: /api/students/{id}/average
Method: GET
Response (200): { "average": 85.0 }
'''

CAFE_ORDERS = '''Cafe Orders API. No authentication.
GET /menu -> 200 [ { "id": 1, "name": "Latte", "price": 60.0, "available": true } ]
POST /menu { "name": "Latte", "price": 60.0 } -> 201 { "id": 1, "name": "Latte", "price": 60.0, "available": true }
POST /orders { "table_number": 4, "menu_id": 1, "quantity": 2 } -> 201 { "id": 1, "table_number": 4, "menu_id": 1, "quantity": 2, "total_price": 120.0, "status": "pending" }
GET /orders?status=pending -> 200 [ { "id": 1, "table_number": 4, "menu_id": 1, "quantity": 2, "total_price": 120.0, "status": "pending" } ]
PUT /orders/{id}/status { "status": "served" } -> 200 { "id": 1, "table_number": 4, "menu_id": 1, "quantity": 2, "total_price": 120.0, "status": "served" }
Status must be one of: pending, preparing, served, paid.
Quantity must be at least 1.
An unknown menu item returns 404 { "detail": "Menu item not found." }
total_price is price times quantity.
'''

TURKISH_TABLES = '''Araç Kiralama Uygulaması - Gereksinim Dokümanı
Giriş sistemi bulunmayacaktır.
| Metot | Adres | Açıklama | Başarılı Yanıt | Hata |
| POST | /api/araclar | Araç ekler | 201 | 400, 409 |
| GET | /api/araclar | Araçları listeler | 200 | - |
| PUT | /api/araclar/{id} | Aracı günceller | 200 | 404 |
| DELETE | /api/araclar/{id} | Aracı siler | 204 | 404 |
Araç alanları:
| Alan | Tip | Zorunlu | Açıklama |
| plaka | metin | Evet | benzersiz |
| marka | metin | Evet | en fazla 50 karakter |
| yil | sayı | Hayır | 1990 ile 2027 arasında |
| gunluk_ucret | ondalık | Evet | sıfırdan büyük olmalı |
Hata yanıtları { "hata": "..." } biçimindedir.
'''

QUOTES_IN_SENTENCES = '''Quote of the Day
The app has two pages: Add Quote and Quotes. There is no login.
The client calls `POST /quotes` with `{"text": "Be yourself.", "author": "Wilde"}` and gets `201` with the saved quote `{"id": 1, "text": "Be yourself.", "author": "Wilde", "likes": 0}`. If the text is missing the server answers `400` with `{"error": "Quote text is required."}`. If the text is longer than 280 characters it answers `400` with `{"error": "Quote is too long."}`.
`GET /quotes` gives `200` and all quotes, newest first. `POST /quotes/{id}/like` adds one like and answers `200` with the quote. `GET /quotes/random` gives one random quote.
'''

TODO_WITH_RECENT = '''Project Title: To-Do List Web Application
1. Overview
A simple web application to manage daily tasks. Stack: FastAPI backend, SQLite database, HTML/JS frontend.
No authentication is required.
2. Pages
Page 1: Add Task - a form with title and due date and an "Add" button. Below the form the last 5 added tasks are listed.
Page 2: Search Tasks - a search box; results show title, due date and whether the task is done.
3. API Endpoints
3.1 Create task
POST /api/tasks
Request body
{
  "title": "Buy milk",
  "due_date": "2026-12-20"
}
Responses
201 Created
{ "id": 1, "title": "Buy milk", "due_date": "2026-12-20", "done": false }
400 Bad Request (empty title)
{ "error": "Task title cannot be empty." }
400 Bad Request (title longer than 100 characters)
{ "error": "Task title must be at most 100 characters." }
409 Conflict (same title exists)
{ "error": "This task already exists." }
3.2 Search tasks
GET /api/tasks/search?q=milk
200 OK
{ "count": 1, "tasks": [ { "id": 1, "title": "Buy milk", "due_date": "2026-12-20", "done": false } ] }
If nothing is found, count is 0 and tasks is an empty list.
3.3 Recent tasks
GET /api/tasks/recent
Returns the 5 most recently added tasks in the same format.
3.4 Complete a task
PATCH /api/tasks/{id}/complete
200 OK
{ "id": 1, "title": "Buy milk", "due_date": "2026-12-20", "done": true }
404 Not Found
{ "error": "Task not found." }
4. Business Rules
- Titles are compared case-insensitively ("buy milk" and "Buy Milk" are the same).
- Leading and trailing spaces are removed before saving.
5. Out of Scope
Editing, deleting, categories, user accounts.
'''

TURKISH_STOCK = '''STOK TAKİP SİSTEMİ - Proje Şartnamesi
1. Amaç: Bir kırtasiyenin ürünlerini ve stok hareketlerini takip eden web uygulaması. Kullanıcı girişi yoktur.
2. Uç Noktalar
2.1 Ürün Ekleme
POST /api/urunler
İstek: { "ad": "Kalem", "fiyat": 12.5, "stok": 100 }
Yanıt 201: { "id": 1, "ad": "Kalem", "fiyat": 12.5, "stok": 100 }
Hata 400: { "hata": "Ürün adı boş olamaz." }
Hata 409: { "hata": "Bu ürün zaten kayıtlı." }
2.2 Ürünleri Listeleme
GET /api/urunler
Yanıt 200: { "adet": 1, "urunler": [ { "id": 1, "ad": "Kalem", "fiyat": 12.5, "stok": 100 } ] }
2.3 Ürün Arama
GET /api/urunler/ara?q=kal
Yanıt 200: { "adet": 1, "urunler": [ { "id": 1, "ad": "Kalem", "fiyat": 12.5, "stok": 100 } ] }
2.4 Stok Güncelleme
PATCH /api/urunler/{id}/stok
İstek: { "stok": 80 }
Yanıt 200: { "id": 1, "ad": "Kalem", "fiyat": 12.5, "stok": 80 }
Hata 400: { "hata": "Stok negatif olamaz." }
Hata 404: { "hata": "Ürün bulunamadı." }
2.5 Ürün Silme
DELETE /api/urunler/{id}
Yanıt 200: { "mesaj": "Ürün silindi." }
Hata 404: { "hata": "Ürün bulunamadı." }
3. Kurallar
- Fiyat sıfırdan büyük olmalıdır.
- Ürün adı en fazla 80 karakter olabilir.
- Liste alfabetik sıralanır.
'''

BLOG_MARKDOWN = '''# Mini Blog API
Simple blog without login.

## Posts
**POST** `/posts`
Request:
```json
{"title": "Hello", "content": "First post", "author": "Ada"}
```
Response `201 Created`:
```json
{"id": 1, "title": "Hello", "content": "First post", "author": "Ada", "created_at": "2026-12-12T10:00:00"}
```
Errors: `422` `{"detail": "Title and content are required."}`

**GET** `/posts` - returns all posts, newest first.
Response `200 OK`:
```json
[{"id": 1, "title": "Hello", "content": "First post", "author": "Ada", "created_at": "2026-12-12T10:00:00"}]
```

**GET** `/posts/{post_id}` - one post with its comments.
```json
{"id": 1, "title": "Hello", "content": "First post", "author": "Ada", "created_at": "2026-12-12T10:00:00", "comments": [{"id": 1, "name": "Bob", "text": "Nice"}]}
```
`404` `{"detail": "Post not found."}`

## Comments
**POST** `/posts/{post_id}/comments`
Request:
```json
{"name": "Bob", "text": "Nice"}
```
Response `201 Created`:
```json
{"id": 1, "post_id": 1, "name": "Bob", "text": "Nice"}
```
`404` `{"detail": "Post not found."}`

**DELETE** `/posts/{post_id}` - `204 No Content`, its comments are deleted too.
'''

ONE_PARAGRAPH = '''Build a small currency note app with FastAPI. No login. Endpoints: POST /notes (title, body) creates a note, GET /notes lists them, GET /notes/{id} returns one, PUT /notes/{id} updates it, DELETE /notes/{id} removes it. Title is required and max 60 characters. Unknown ids return 404.'''

POLLS = '''Poll App Specification
No user accounts.
Endpoint 1: Create Poll
Method: POST
URL: /api/polls
Body: { "question": "Tea or coffee?", "options": ["Tea", "Coffee"] }
Success: 201 { "id": 1, "question": "Tea or coffee?", "options": ["Tea", "Coffee"], "votes": [0, 0] }
Error: 400 { "error": "Question cannot be empty." }
Endpoint 2: List Polls
Method: GET
URL: /api/polls
Success: 200 [ { "id": 1, "question": "Tea or coffee?", "options": ["Tea", "Coffee"], "votes": [0, 0] } ]
Endpoint 3: Vote
Method: POST
URL: /api/polls/{id}/vote
Body: { "option": "Tea" }
Success: 200 { "id": 1, "question": "Tea or coffee?", "options": ["Tea", "Coffee"], "votes": [1, 0] }
Error: 400 { "error": "Unknown option." }
Error: 404 { "error": "Poll not found." }
'''

CAMEL_CASE = '''# Library REST API
No login is needed.
### POST /api/books
Request: { "bookTitle": "Dune", "authorName": "Herbert", "publishYear": 1965, "ISBN": "978" }
Response: 201 { "id": 1, "bookTitle": "Dune", "authorName": "Herbert", "publishYear": 1965, "ISBN": "978", "isAvailable": true }
400 { "error": "bookTitle is required." }
409 { "error": "This book already exists." }
publishYear must be between 1450 and 2026.
### GET /api/books?authorName=Herbert
Response: 200 { "totalCount": 1, "bookList": [ { "id": 1, "bookTitle": "Dune", "authorName": "Herbert", "publishYear": 1965, "ISBN": "978", "isAvailable": true } ] }
### GET /api/books/{bookId}
Response: 200 { "id": 1, "bookTitle": "Dune", "authorName": "Herbert", "publishYear": 1965, "ISBN": "978", "isAvailable": true }
404 { "error": "Book not found." }
### POST /api/reviews
Request: { "bookId": 1, "reviewText": "Great", "starCount": 5 }
Response: 201 { "id": 1, "bookId": 1, "reviewText": "Great", "starCount": 5, "createdAt": "2026-12-12T10:00:00" }
404 { "error": "Book not found." }
starCount must be between 1 and 5.
'''

CAMEL_SIGN_IN = '''# Task Manager API
POST /api/auth/register
Body: { "fullName": "Ali Veli", "emailAddress": "ali@x.com", "password": "secret12" }
201 { "id": 1, "fullName": "Ali Veli", "emailAddress": "ali@x.com" }
409 { "message": "Email already in use." }
POST /api/auth/login
Body: { "emailAddress": "ali@x.com", "password": "secret12" }
200 { "accessToken": "abc" }
401 { "message": "Wrong email or password." }
Users see only their own tasks.
POST /api/tasks
Body: { "taskName": "Buy milk", "dueDate": "2026-12-20" }
201 { "id": 1, "taskName": "Buy milk", "dueDate": "2026-12-20", "isDone": false }
400 { "message": "taskName is required." }
GET /api/tasks
200 [ { "id": 1, "taskName": "Buy milk", "dueDate": "2026-12-20", "isDone": false } ]
PATCH /api/tasks/{taskId}/toggle
200 { "id": 1, "taskName": "Buy milk", "dueDate": "2026-12-20", "isDone": true }
404 { "message": "Task not found." }
'''

EVENT_CAPACITY = '''# Event Registration API
Users sign up and log in.
POST /api/register
Request: { "username": "ali", "password": "secret12" }
201 { "id": 1, "username": "ali" }
POST /api/login
Request: { "username": "ali", "password": "secret12" }
200 { "token": "abc" }
POST /api/events
Request: { "title": "Concert", "date": "2026-12-30", "capacity": 50 }
201 { "id": 1, "title": "Concert", "date": "2026-12-30", "capacity": 50 }
400 { "error": "Title is required." }
GET /api/events
200 [ { "id": 1, "title": "Concert", "date": "2026-12-30", "capacity": 50 } ]
POST /api/events/{id}/register
201 { "id": 1, "event_id": 1, "user_id": 2 }
404 { "error": "Event not found." }
409 { "error": "This event is full." }
Rules:
- When the number of registrations reaches the capacity, no more registrations are accepted.
- A user can register for an event only once.
'''

SHOP_STOCK = '''Shop API (no login)
POST /products { "name": "Pen", "price": 10.0, "stock": 5 } -> 201 { "id": 1, "name": "Pen", "price": 10.0, "stock": 5 }
GET /products -> 200 [ { "id": 1, "name": "Pen", "price": 10.0, "stock": 5 } ]
GET /products/{id} -> 200 { "id": 1, "name": "Pen", "price": 10.0, "stock": 5 }, 404 { "error": "Product not found." }
POST /orders { "product_id": 1, "quantity": 2 } -> 201 { "id": 1, "product_id": 1, "quantity": 2, "total": 20.0 }
If there is not enough stock the order is refused: 409 { "error": "Not enough stock." }
Each order decreases the stock of the product.
GET /orders -> 200 [ { "id": 1, "product_id": 1, "quantity": 2, "total": 20.0 } ]
'''

TURKISH_LIBRARY = '''Kütüphane Sistemi. Kullanıcılar kayıt olur ve giriş yapar.
POST /api/kayit
İstek: { "kullanici_adi": "ali", "sifre": "gizli123" }
Yanıt 201: { "id": 1, "kullanici_adi": "ali" }
POST /api/giris
İstek: { "kullanici_adi": "ali", "sifre": "gizli123" }
Yanıt 200: { "token": "abc" }
Hata 401: { "hata": "Kullanıcı adı veya şifre hatalı." }
POST /api/kitaplar
İstek: { "baslik": "Sefiller", "yazar": "Hugo" }
Yanıt 201: { "id": 1, "baslik": "Sefiller", "yazar": "Hugo" }
GET /api/kitaplar
Yanıt 200: [ { "id": 1, "baslik": "Sefiller", "yazar": "Hugo" } ]
POST /api/kitaplar/{id}/odunc
Yanıt 201: { "id": 1, "kitap_id": 1, "durum": "aktif" }
Hata 409: { "hata": "Bu kitap zaten ödünçte." }
POST /api/kitaplar/{id}/iade
Yanıt 200: { "id": 1, "kitap_id": 1, "durum": "iade edildi" }
DELETE /api/kitaplar/{id}
Yanıt 204
Hata 409: { "hata": "Ödünçteki kitap silinemez." }
Hata 404: { "hata": "Kitap bulunamadı." }
'''

HOTEL_DATES = '''# Hotel Booking API
No authentication.
### POST /api/rooms
Request body: { "number": "101", "type": "double", "price_per_night": 80.0 }
201 { "id": 1, "number": "101", "type": "double", "price_per_night": 80.0 }
409 { "error": "Room number already exists." }
### GET /api/rooms
200 [ { "id": 1, "number": "101", "type": "double", "price_per_night": 80.0 } ]
### POST /api/bookings
Request body: { "room_id": 1, "guest_name": "Ali", "check_in": "2026-12-20", "check_out": "2026-12-22" }
201 { "id": 1, "room_id": 1, "guest_name": "Ali", "check_in": "2026-12-20", "check_out": "2026-12-22", "status": "confirmed" }
400 { "error": "check_out must be after check_in." }
404 { "error": "Room not found." }
409 { "error": "Room is already booked for these dates." }
### GET /api/bookings
200 [ { "id": 1, "room_id": 1, "guest_name": "Ali", "check_in": "2026-12-20", "check_out": "2026-12-22", "status": "confirmed" } ]
### POST /api/bookings/{id}/cancel
200 { "id": 1, "status": "cancelled" }
404 { "error": "Booking not found." }
409 { "error": "Booking is already cancelled." }
'''

PAGED_LIST = '''# Product Catalog
No login required.
GET /api/products?page=1&limit=10&sort=price&order=desc
Returns 200:
{ "items": [ { "id": 1, "name": "Pen", "price": 10.5, "category": "office" } ], "total": 1, "page": 1, "limit": 10 }
Default page is 1 and default limit is 10.
GET /api/products?category=office
Returns only the products of that category.
POST /api/products
Body: { "name": "Pen", "price": 10.5, "category": "office" }
Returns 201 { "id": 1, "name": "Pen", "price": 10.5, "category": "office" }
Returns 400 { "error": "Name is required." } when the name is empty
Returns 400 { "error": "Price must be greater than 0." }
PUT /api/products/{id}
Body: { "name": "Pen", "price": 10.5, "category": "office" }
Returns 200 { "id": 1, "name": "Pen", "price": 10.5, "category": "office" }
Returns 404 { "error": "Product not found." }
DELETE /api/products/{id}
Returns 204
Returns 404 { "error": "Product not found." }
'''

TURKISH_SUMMARY = '''Harcama Takip Uygulaması
Giriş gerekmez.
1) POST /api/harcamalar
 Gövde: { "aciklama": "Market", "tutar": 250.5, "kategori": "gıda", "tarih": "2026-12-10" }
 Başarılı: 201 { "id": 1, "aciklama": "Market", "tutar": 250.5, "kategori": "gıda", "tarih": "2026-12-10" }
 Tutar 0'dan büyük olmalı, değilse 400 { "hata": "Tutar sıfırdan büyük olmalıdır." }
 Açıklama boşsa 400 { "hata": "Açıklama zorunludur." }
2) GET /api/harcamalar
 200 [ { "id": 1, "aciklama": "Market", "tutar": 250.5, "kategori": "gıda", "tarih": "2026-12-10" } ]
3) GET /api/harcamalar/ozet
 200 { "toplam": 250.5, "adet": 1 }
4) DELETE /api/harcamalar/{id}
 200 { "mesaj": "Harcama silindi." }
 404 { "hata": "Harcama bulunamadı." }
'''

BLOG_OWNERS = '''# Blog with accounts
POST /auth/register { "username": "ali", "email": "ali@x.com", "password": "secret12" } -> 201 { "id": 1, "username": "ali", "email": "ali@x.com" }
409 { "error": "Username already taken." }
POST /auth/login { "username": "ali", "password": "secret12" } -> 200 { "token": "abc" }
401 { "error": "Invalid credentials." }
GET /auth/me -> 200 { "id": 1, "username": "ali", "email": "ali@x.com" }
Requests without a valid token get 401 { "error": "Unauthorized." }
GET /posts (public) -> 200 [ { "id": 1, "title": "Hi", "content": "text", "author": "ali" } ]
POST /posts { "title": "Hi", "content": "text" } -> 201 { "id": 1, "title": "Hi", "content": "text", "author": "ali" }
PUT /posts/{id} { "title": "Hi", "content": "text" } -> 200 { "id": 1, "title": "Hi", "content": "text", "author": "ali" }
403 { "error": "You can only edit your own posts." }
DELETE /posts/{id} -> 204
403 { "error": "You can only delete your own posts." }
404 { "error": "Post not found." }
'''

EMPLOYEE_TABLE = '''# Employee Directory
There is no authentication.
Departments: id, name
Employees: id, full_name, email, salary, department_id
| Method | Path | Description |
|---|---|---|
| POST | /api/departments | Create a department. 409 { "error": "Department already exists." } |
| GET | /api/departments | List departments |
| DELETE | /api/departments/{id} | Delete. 409 { "error": "Department has employees." } |
| POST | /api/employees | Create an employee. 400 { "error": "Email is not valid." } 404 { "error": "Department not found." } |
| GET | /api/employees | List employees, optional ?department_id= filter |
| GET | /api/departments/{id}/employees | Employees of the department |
'''

GROUPED_SUMMARY = '''# Expense Tracker API (no login)
POST /expenses { "title": "Lunch", "amount": 12.5, "category": "food", "date": "2026-12-01" } -> 201 { "id": 1, "title": "Lunch", "amount": 12.5, "category": "food", "date": "2026-12-01" }
400 { "error": "Amount must be positive." }
GET /expenses -> 200 [ { "id": 1, "title": "Lunch", "amount": 12.5, "category": "food", "date": "2026-12-01" } ]
GET /expenses/by-category -> 200 [ { "category": "food", "total": 12.5, "count": 1 } ]
GET /expenses/stats -> 200 { "total": 12.5, "average": 12.5, "highest": 12.5, "count": 1, "by_category": { "food": 12.5 } }
'''

COURT_HOURS = '''# Halı Saha Rezervasyon
Kullanıcılar kayıt olup giriş yapar. Herkes sadece kendi rezervasyonlarını görür.
POST /api/auth/register
İstek: { "email": "ali@x.com", "password": "gizli123" }
201: { "id": 1, "email": "ali@x.com" }
400: { "error": "Geçerli bir e-posta giriniz." }
POST /api/auth/login
İstek: { "email": "ali@x.com", "password": "gizli123" }
200: { "token": "abc" }
GET /api/sahalar
200: [ { "id": 1, "ad": "Saha 1", "saatlik_ucret": 500.0 } ]
POST /api/sahalar
İstek: { "ad": "Saha 1", "saatlik_ucret": 500.0 }
201: { "id": 1, "ad": "Saha 1", "saatlik_ucret": 500.0 }
POST /api/rezervasyonlar
İstek: { "saha_id": 1, "tarih": "2026-12-20", "baslangic_saati": "18:00", "bitis_saati": "19:00" }
201: { "id": 1, "saha_id": 1, "tarih": "2026-12-20", "baslangic_saati": "18:00", "bitis_saati": "19:00", "durum": "aktif" }
409: { "error": "Saha bu saatlerde dolu." }
404: { "error": "Saha bulunamadı." }
GET /api/rezervasyonlar
200: [ { "id": 1, "saha_id": 1, "tarih": "2026-12-20", "baslangic_saati": "18:00", "bitis_saati": "19:00", "durum": "aktif" } ]
DELETE /api/rezervasyonlar/{id}
204
'''

SCHOOL_LONG = '''# School Management System — Technical Specification
Version 1.2
## 1. Purpose
The system manages teachers, courses, students, classrooms and enrollments of a small school.
Authentication is out of scope for this version.
## 2. Technology
Any backend technology, a single page, SQLite or in-memory storage.
## 3. API

### teachers — create
`POST /api/v1/teachers`
Request:
```json
{ "name": "Ayse Kaya", "branch": "Math" }
```
Response `201 Created`:
```json
{ "id": 1,  "name": "Ayse Kaya", "branch": "Math" }
```
Errors:
| Status | Case | Body |
|---|---|---|
| 400 | Missing name | { "error": "Teacher name is required." } |

`GET /api/v1/teachers` — list all teachers
Response `200 OK`: [ { "id": 1,  "name": "Ayse Kaya", "branch": "Math" } ]

`GET /api/v1/teachers/{id}` — one teacher
Response `200 OK`: { "id": 1,  "name": "Ayse Kaya", "branch": "Math" }
`404` { "error": "Teacher not found." }

`PUT /api/v1/teachers/{id}` — update
Request: { "name": "Ayse Kaya", "branch": "Math" }
Response `200 OK`: { "id": 1,  "name": "Ayse Kaya", "branch": "Math" }

`DELETE /api/v1/teachers/{id}`
Response `204 No Content`

### courses — create
`POST /api/v1/courses`
Request:
```json
{ "name": "Algebra", "credit": 4, "teacher_id": 1 }
```
Response `201 Created`:
```json
{ "id": 1,  "name": "Algebra", "credit": 4, "teacher_id": 1 }
```
Errors:
| Status | Case | Body |
|---|---|---|
| 400 | Missing name | { "error": "Course name is required." } |

`GET /api/v1/courses` — list all courses
Response `200 OK`: [ { "id": 1,  "name": "Algebra", "credit": 4, "teacher_id": 1 } ]

`GET /api/v1/courses/{id}` — one course
Response `200 OK`: { "id": 1,  "name": "Algebra", "credit": 4, "teacher_id": 1 }
`404` { "error": "Course not found." }

`PUT /api/v1/courses/{id}` — update
Request: { "name": "Algebra", "credit": 4, "teacher_id": 1 }
Response `200 OK`: { "id": 1,  "name": "Algebra", "credit": 4, "teacher_id": 1 }

`DELETE /api/v1/courses/{id}`
Response `204 No Content`

### students — create
`POST /api/v1/students`
Request:
```json
{ "name": "Ali Can", "number": "2026001", "class_level": 9 }
```
Response `201 Created`:
```json
{ "id": 1,  "name": "Ali Can", "number": "2026001", "class_level": 9 }
```
Errors:
| Status | Case | Body |
|---|---|---|
| 400 | Missing name | { "error": "Student name is required." } |

`GET /api/v1/students` — list all students
Response `200 OK`: [ { "id": 1,  "name": "Ali Can", "number": "2026001", "class_level": 9 } ]

`GET /api/v1/students/{id}` — one student
Response `200 OK`: { "id": 1,  "name": "Ali Can", "number": "2026001", "class_level": 9 }
`404` { "error": "Student not found." }

`PUT /api/v1/students/{id}` — update
Request: { "name": "Ali Can", "number": "2026001", "class_level": 9 }
Response `200 OK`: { "id": 1,  "name": "Ali Can", "number": "2026001", "class_level": 9 }

`DELETE /api/v1/students/{id}`
Response `204 No Content`

### classrooms — create
`POST /api/v1/classrooms`
Request:
```json
{ "name": "B-12", "capacity": 30 }
```
Response `201 Created`:
```json
{ "id": 1,  "name": "B-12", "capacity": 30 }
```
Errors:
| Status | Case | Body |
|---|---|---|
| 400 | Missing name | { "error": "Classroom name is required." } |

`GET /api/v1/classrooms` — list all classrooms
Response `200 OK`: [ { "id": 1,  "name": "B-12", "capacity": 30 } ]

`GET /api/v1/classrooms/{id}` — one classroom
Response `200 OK`: { "id": 1,  "name": "B-12", "capacity": 30 }
`404` { "error": "Classroom not found." }

`PUT /api/v1/classrooms/{id}` — update
Request: { "name": "B-12", "capacity": 30 }
Response `200 OK`: { "id": 1,  "name": "B-12", "capacity": 30 }

`DELETE /api/v1/classrooms/{id}`
Response `204 No Content`

### enrollments
`POST /api/v1/enrollments`
Request: { "student_id": 1, "course_id": 1 }
Response `201 Created`: { "id": 1, "student_id": 1, "course_id": 1, "created_at": "2026-12-12T10:00:00" }
`409` { "error": "Student is already enrolled in this course." }
`404` { "error": "Student not found." }
`GET /api/v1/students/{id}/enrollments`
Response `200 OK`: [ { "id": 1, "student_id": 1, "course_id": 1, "created_at": "2026-12-12T10:00:00" } ]
`DELETE /api/v1/enrollments/{id}`
Response `204 No Content`
### dashboard
`GET /api/v1/dashboard`
Response `200 OK`: { "total_teachers": 1, "total_courses": 1, "total_students": 1 }
## 4. Out of scope
Authentication, payments, e-mail notifications, file upload.
## 5. Acceptance criteria
- Credit must be between 1 and 8.
- Student number must be unique.
'''

CURL_EXAMPLES = r'''# Contact Book
Simple contact list, no login.

Create a contact:
```bash
curl -X POST http://localhost:8000/api/contacts -H "Content-Type: application/json" -d '{"name": "Ali", "phone": "5551112233", "email": "ali@x.com"}'
```
Response (201):
```json
{"id": 1, "name": "Ali", "phone": "5551112233", "email": "ali@x.com"}
```
List contacts:
```bash
curl http://localhost:8000/api/contacts
```
Response (200):
```json
[{"id": 1, "name": "Ali", "phone": "5551112233", "email": "ali@x.com"}]
```
Delete a contact:
```bash
curl -X DELETE http://localhost:8000/api/contacts/1
```
Response (200): {"message": "Contact deleted."}
If the contact does not exist: 404 {"error": "Contact not found."}
Name is required: 400 {"error": "Name is required."}
Phone must be 10 digits: 400 {"error": "Phone must be 10 digits."}
'''

SCENARIOS = r'''# Ticket Tracker Specification
Endpoints: POST /api/tickets, GET /api/tickets, GET /api/tickets/{id}, PATCH /api/tickets/{id}, DELETE /api/tickets/{id}
No authentication is needed.
Ticket fields
- id (integer)
- title (string, required, max 80 characters)
- priority (one of low, medium, high; default medium)
- status (one of open, in_progress, closed; default open)
- created_at (datetime)

Scenario: Create a ticket
Given the tracker is empty
When the client sends POST /api/tickets with {"title": "Printer broken", "priority": "high"}
Then the response status is 201
And the body is {"id": 1, "title": "Printer broken", "priority": "high", "status": "open", "created_at": "2026-12-12T10:00:00"}

Scenario: Missing title
When the client sends POST /api/tickets with {"priority": "high"}
Then the response status is 400
And the body is {"error": "Title is required."}

Scenario: Change status
When the client sends PATCH /api/tickets/1 with {"status": "closed"}
Then the response status is 200

Scenario: Wrong status
When the client sends PATCH /api/tickets/1 with {"status": "done"}
Then the response status is 400
And the body is {"error": "Invalid status."}

Scenario: Unknown ticket
When the client sends GET /api/tickets/99
Then the response status is 404
And the body is {"error": "Ticket not found."}

Scenario: Filter by status
When the client sends GET /api/tickets?status=open
Then the response status is 200
And the body is a list of the open tickets
'''

ADMIN_FIRST_USER = r'''# Cinema API
Users: username, password. Roles: admin and user. The first registered user is admin... all others are user.
POST /register {"username": "ali", "password": "secret12"} -> 201 {"id": 1, "username": "ali", "role": "user"}
POST /login {"username": "ali", "password": "secret12"} -> 200 {"token": "abc"}
GET /movies -> 200 [{"id": 1, "title": "Dune", "duration": 155}] (public)
POST /movies {"title": "Dune", "duration": 155} -> 201 {"id": 1, "title": "Dune", "duration": 155} (admin only)
403 {"error": "Admin only."}
POST /tickets {"movie_id": 1, "seat": "A1"} -> 201 {"id": 1, "movie_id": 1, "seat": "A1", "user_id": 1}
409 {"error": "Seat already taken."}
GET /tickets -> 200 [{"id": 1, "movie_id": 1, "seat": "A1", "user_id": 1}] only the user's own tickets
'''

ACCESS_COLUMN = r'''# Library API
Roles: librarian and member. Sign-up has a role.
| Method | Path | Access | Description |
|---|---|---|---|
| POST | /api/register | Public | Sign up with {"username": "ali", "password": "secret12", "role": "member"} |
| POST | /api/login | Public | Returns {"token": "..."} |
| GET | /api/books | Member | List books |
| POST | /api/books | Librarian | Add {"title": "Dune", "author": "Herbert"} |
| PUT | /api/books/{id} | Librarian | Edit a book |
| DELETE | /api/books/{id} | Librarian | Delete a book |
| POST | /api/books/{id}/borrow | Member | Borrow the book |
| GET | /api/loans | Member | The user's loans |
Errors: 400 {"error": "Title is required."}, 403 {"error": "You do not have permission."}, 404 {"error": "Book not found."}
'''

ADMIN_ACCOUNT = r'''Event Platform. Users sign up with POST /auth/register {"email": "a@x.com", "password": "secret12"} and log in with POST /auth/login {"email": "a@x.com", "password": "secret12"} -> 200 {"accessToken": "x"}.
There is a default admin account: admin@site.com / admin1234.
Endpoints: GET /events, POST /events {"title": "Expo", "date": "2026-12-20"}, DELETE /events/{id}, POST /events/{id}/join, GET /me/events.
Only admins can create or delete events. Every user can join events.
If somebody else tries, the API answers 403 {"message": "Forbidden."}.
'''
