# MinIO removed its community images from Docker Hub (minio/minio) and
# closed anonymous pulls on quay.io, so the server is installed from the
# Alpine community repository instead. curl is needed for the healthcheck.
FROM alpine:3.22

RUN apk add --no-cache minio curl

ENTRYPOINT ["minio"]
