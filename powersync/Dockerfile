# PowerSync for App Platform: the official image with our config baked in (build context: this folder).
# Keep the version in step with docker-compose.yml.
FROM journeyapps/powersync-service:1.29.1

COPY service.deploy.yaml /config/service.yaml
COPY sync-config.yaml /config/sync-config.yaml

ENV POWERSYNC_CONFIG_PATH=/config/service.yaml

# One process for the API and replication (enough for staging and launch; split with -r api / -r sync later).
CMD ["start", "-r", "unified"]
