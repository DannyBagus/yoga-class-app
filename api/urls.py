from django.urls import path
from .views import *

urlpatterns = [
    path('courses/', CoursesListView.as_view(), name='courses-list'),
    path('user-bookings/<str:email>/', UserBookingsView.as_view(), name='user-bookings'),
    path('workbench/courses/', WorkbenchCoursesView.as_view(), name='workbench-courses'),
]

# --- Interne API fuer den Claude-Connector yoga-mcp (siehe api/mcp_views.py) ---
from . import mcp_views  # noqa: E402

urlpatterns += [
    path('mcp/categories/', mcp_views.CategoriesView.as_view(), name='mcp-categories'),
    path('mcp/courses/', mcp_views.CoursesView.as_view(), name='mcp-courses'),
    path('mcp/courses/create/', mcp_views.CourseCreateView.as_view(), name='mcp-course-create'),
    path('mcp/courses/<int:course_id>/', mcp_views.CourseDetailView.as_view(), name='mcp-course'),
    path('mcp/courses/<int:course_id>/cancel/', mcp_views.CourseCancelView.as_view(),
         name='mcp-course-cancel'),
    path('mcp/customers/', mcp_views.CustomersView.as_view(), name='mcp-customers'),
    path('mcp/customers/<str:ref>/', mcp_views.CustomerDetailView.as_view(), name='mcp-customer'),
    path('mcp/purchases/', mcp_views.PurchasesView.as_view(), name='mcp-purchases'),
    path('mcp/cancellations/', mcp_views.CancellationsView.as_view(), name='mcp-cancellations'),
]
