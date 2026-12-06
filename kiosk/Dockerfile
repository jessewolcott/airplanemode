# The HDMI kiosk (decision 0031): TV Board full screen on a TV plugged into the box.
# cage (a one-window Wayland compositor) + Chromium, started and stopped by run.sh.
# Built on the box like the admin service; only with the "hdmi" compose profile.
FROM alpine:3.24
RUN apk add --no-cache cage chromium seatd wlr-randr grim su-exec tini mesa-dri-gallium tzdata \
        font-noto font-noto-emoji \
    && adduser -D -H -u 10002 kiosk
COPY policy.json /etc/chromium/policies/managed/airplanemode.json
COPY run.sh session.sh screenshot.sh /kiosk/
RUN chmod 755 /kiosk/*.sh
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["/kiosk/run.sh"]
