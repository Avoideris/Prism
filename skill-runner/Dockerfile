FROM docker:27-cli AS docker_cli
FROM python:3.12-slim-bookworm
COPY --from=docker_cli /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /srv
COPY runner.py /srv/runner.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8090
USER 10001:10001
CMD ["python", "/srv/runner.py"]