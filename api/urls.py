from django.urls import path
from .resources import RESOURCES
from .views import endpoint

app_name = 'api'
urlpatterns = [
    path('summary/', endpoint, {'resource': 'summary'}, name='summary'),
    path('jobs/<str:job_id>/documents/', endpoint, {'resource': 'documents'}, name='documents'),
    path('documents/<str:pk>/text/', endpoint, {'resource': 'documents', 'document_action': 'text'}, name='document-text'),
    path('documents/<str:pk>/download/', endpoint, {'resource': 'documents', 'document_action': 'download'}, name='document-download'),
]
for resource in RESOURCES:
    if resource == 'documents':
        continue
    urlpatterns += [
        path(f'{resource}/', endpoint, {'resource': resource}, name=f'{resource}-list'),
        path(f'{resource}/<str:pk>/', endpoint, {'resource': resource}, name=f'{resource}-detail'),
    ]
urlpatterns += [path('', endpoint), path('<path:unknown>', endpoint)]
