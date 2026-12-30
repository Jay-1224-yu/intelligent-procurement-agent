FROM scratch
COPY --chmod=755 qdrant /usr/bin/qdrant
WORKDIR /qdrant
COPY ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY static-build/dist/ /qdrant/static/
ENV QDRANT__SERVICE__HOST=0.0.0.0
ENTRYPOINT ["/usr/bin/qdrant"]
