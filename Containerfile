# EN: image-keeper: copies of the local images that Podman Quadlet units use.
#     podman build -t localhost/image-keeper:1.1.2 .
#   The tests run during the build: if they fail, there is no image.
# RU: image-keeper: копии локальных образов, которые используют юниты Podman Quadlet.
#     podman build -t localhost/image-keeper:1.1.2 .
#   Тесты идут во время сборки: если они не прошли, образа не будет.
FROM docker.io/library/python:3.13-alpine

RUN apk add --no-cache zstd tzdata

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

WORKDIR /app
COPY image_keeper ./image_keeper
COPY tests/test_keeper.py tests/test_proxy.py ./tests/
RUN python -m unittest discover -s tests -q && rm -rf tests

# EN: Root inside, but with no capabilities (the unit drops them all): the copies folder and the Quadlet
#   units belong to root on the host, and some unit files may be readable by root only.
# RU: Внутри root, но без привилегий (юнит снимает все capabilities): папка копий и юниты Quadlet
#   на хосте принадлежат root, а некоторые файлы юнитов может читать только root.
EXPOSE 9890/tcp
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-m", "image_keeper", "healthcheck"]
ENTRYPOINT ["python", "-m", "image_keeper"]
CMD ["run"]
