#
# Tweak the solr server
#
# Perhaps with commands:
#     docker build -t solr-emlo:0.5.0 .
#     production:
#       docker run --name solr-emlo -v $(pwd)/../data-solr:/data-solr -d solr-emlo:0.5.0
#     developing:
#       (You will likely need to change access rights on the solr folder)
#       docker run --name solr-emlo-dev  -v $(pwd)/../data-solr:/data-solr -v $(pwd)/solr/home:/opt/solr/server/solr/home -p 8983:8983 solr-emlo:0.5.0
FROM solr:9.10.1

LABEL version="0.5.0"

# More heap, solr home as before, and allow the cores to keep their data in /data-solr
ENV SOLR_HEAP=2048m \
    SOLR_HOME=/opt/solr/server/solr/home \
    SOLR_OPTS="-Dsolr.allowPaths=/data-solr"

# Solr core configuration (including solr.xml, which Solr 9 needs in the home folder)
ADD /solr/home /opt/solr/server/solr/home

# Allow solr to write to folders
USER root
RUN mkdir -p /data-solr && chown -R solr:solr /data-solr /opt/solr/server/solr/home
USER solr
