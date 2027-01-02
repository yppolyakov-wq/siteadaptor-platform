from django.urls import path

from apps.documents import views as document_views

from . import views

app_name = "events"

urlpatterns = [
    path("", views.event_list, name="list"),
    path("genres/", views.genres_save, name="genres"),  # FB-34.70.1: POST карточки «Genres»
    path("teachers/", views.teacher_list, name="teacher-list"),
    path("teachers/new/", views.teacher_create, name="teacher-create"),
    path("teachers/<uuid:pk>/edit/", views.teacher_edit, name="teacher-edit"),
    path("teachers/<uuid:pk>/delete/", views.teacher_delete, name="teacher-delete"),
    # MT-1: тур-продукты (контент + маршрут); заезды — обычные события.
    path("touren/", views.tour_list, name="tour-list"),
    path("touren/<uuid:pk>/", views.tour_edit, name="tour-edit"),
    path("new/", views.event_create, name="create"),
    # H1.2: инлайн-правка заголовка/описания события на детальной витрине (?preview=1).
    path("inline-edit/", views.event_inline_edit, name="event-inline-edit"),
    path("photo-edit/", views.event_photo_edit, name="event-photo-edit"),
    path("<uuid:pk>/", views.event_detail, name="detail"),
    path("<uuid:pk>/edit/", views.event_edit, name="edit"),
    path("<uuid:pk>/action/", views.event_action, name="action"),
    # D2.4: self-serve продвижение события в агрегаторе.
    path("<uuid:pk>/feature/", views.event_feature, name="feature"),
    path("<uuid:pk>/feature/checkout/", views.event_feature_checkout, name="feature-checkout"),
    path("<uuid:pk>/series/", views.event_series, name="series"),  # RT3 recurring
    path("<uuid:pk>/tickets/add/", views.ticket_add, name="ticket-add"),
    path("<uuid:pk>/tickets/<uuid:tid>/action/", views.ticket_action, name="ticket-action"),
    # DC-7: карточка билета (раньше вели на страницу события — билет там терялся).
    path("ticket/<uuid:pk>/", views.ticket_detail, name="ticket-detail"),
    path("<uuid:pk>/roster.csv", views.roster_csv, name="roster-csv"),
    # MT-2: кто из участников заезда сдал документы.
    path("<uuid:pk>/dokumente/", document_views.event_documents, name="documents"),
    # MT-4/5/6: логистика по точкам, экономика заезда и чек-лист подготовки.
    path("<uuid:pk>/logistik/", views.event_logistics, name="logistics"),
    path("<uuid:pk>/waitlist/notify/", views.waitlist_notify, name="waitlist-notify"),
    # RT1: Check-in билета по QR (организатор сканирует камерой → отмечает гостя).
    path("checkin/<str:code>/", views.checkin, name="checkin"),
    # RT4: блог/новости в кабинете.
    # CM-1: блог переехал на /dashboard/blog/ (модуль "blog", urls_tenant) —
    # first-class для всех архетипов, без гейта events.
]
