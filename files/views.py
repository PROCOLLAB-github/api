from django.db import transaction
from rest_framework import generics
from rest_framework import permissions, status
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from files.service import store_user_file, uploads_cdn
from files.models import UserFile
from files.serializers import UserFileSerializer
from partner_programs.retired_data import used_by_archived_record
from projects.application_files import APPLICATION_FILE_IN_USE, used_by_competitive_project


class FileView(generics.GenericAPIView):
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]
    serializer_class = UserFileSerializer
    queryset = UserFile.objects.all()

    cdn = uploads_cdn

    @transaction.atomic
    def post(self, request):
        """
        Creates a UserFile object and uploads the file to Selectel
        """

        original = request.query_params.get("preserve_original", "false")
        if original not in {"true", "false"}:
            return Response(
                {"detail": "Укажите true или false для preserve_original."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        upload = request.FILES.get("file")
        if upload is None:
            return Response({"detail": "Выберите файл."}, status=status.HTTP_400_BAD_REQUEST)
        file = store_user_file(self.cdn, upload, request.user, preserve_original=original == "true")
        return Response({"url": file.link}, status=status.HTTP_201_CREATED)

    @transaction.atomic
    def delete(self, request, *args, **kwargs):
        """deletes the file (only if the request is sent by the user who owns it!)
        The link has to be specified in the JSON body, not in the URL arguments.
        """
        # get the link from the query
        if request.query_params and (request.query_params.get("link") is not None):
            link = request.query_params.get("link")
        else:
            return Response(
                {
                    "error": "you have to pass the link of the object you want to delete in query parameters"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        instance = get_object_or_404(self.get_queryset().select_for_update(), link=link)
        if instance.user != request.user:
            return Response(status=status.HTTP_403_FORBIDDEN)
        if used_by_archived_record(instance.link):
            return Response(
                {"code": "file_in_use", "detail": "Файл используется в архивной записи.",
                 "errors": [], "meta": {}},
                status=status.HTTP_409_CONFLICT,
            )
        if used_by_competitive_project(instance.link):
            return Response(
                {"code": "project_application_file_in_use", "detail": APPLICATION_FILE_IN_USE},
                status=status.HTTP_409_CONFLICT,
            )
        self.cdn.delete(instance.link)  # delete the file via api
        instance.delete()  # delete the UserFile object
        return Response(status=status.HTTP_204_NO_CONTENT)
