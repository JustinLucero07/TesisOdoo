/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

/**
 * Compartir fotos de una propiedad por WhatsApp desde Odoo.
 *
 * Las fotos se descargan al abrir la ventana: el menú de compartir del
 * teléfono solo se abre si se pide en el mismo toque del botón, sin esperas.
 * Donde ese menú no existe (computadora), se descargan las fotos en un ZIP,
 * se copia el mensaje y se abre WhatsApp para arrastrarlas al chat.
 */
export class WhatsappPhotosShare extends Component {
    static template = "estate_social.WhatsappPhotosShare";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.actionService = useService("action");
        const params = this.props.action?.params || {};
        this.imageIds = params.image_ids || [];
        this.phone = params.phone || "";
        this.title = params.title || "Propiedad";
        this.state = useState({
            text: params.text || "",
            files: [],
            loading: true,
            busy: false,
        });
        onWillStart(() => this.prefetch());
    }

    thumbUrl(id) {
        return `/web/image/estate.property.image/${id}/image/300x300`;
    }

    async prefetch() {
        const files = [];
        for (const [i, id] of this.imageIds.entries()) {
            try {
                const resp = await fetch(`/web/image/estate.property.image/${id}/image`);
                const blob = await resp.blob();
                const type = blob.type || "image/jpeg";
                const ext = (type.split("/")[1] || "jpg").replace("jpeg", "jpg");
                files.push(new File([blob], `foto_${i + 1}.${ext}`, { type }));
            } catch {
                // Una foto que no baja no impide compartir las demás.
            }
        }
        this.state.files = files;
        this.state.loading = false;
    }

    get canShareFiles() {
        try {
            return Boolean(
                navigator.canShare &&
                    this.state.files.length &&
                    navigator.canShare({ files: this.state.files })
            );
        } catch {
            return false;
        }
    }

    async shareNative() {
        try {
            await navigator.share({
                files: this.state.files,
                text: this.state.text,
                title: this.title,
            });
            this.close();
        } catch (error) {
            if (error?.name !== "AbortError") {
                this.notification.add(
                    "No se pudo abrir el menú de compartir. Usa “Descargar fotos y abrir WhatsApp”.",
                    { type: "warning" }
                );
            }
        }
    }

    async downloadAndOpen() {
        // WhatsApp se abre primero, dentro del mismo toque (si no, el navegador
        // lo bloquea como ventana emergente).
        const wa = `https://wa.me/${this.phone}?text=${encodeURIComponent(this.state.text)}`;
        browser.open(wa, "_blank");
        try {
            await navigator.clipboard?.writeText(this.state.text);
        } catch {
            // Sin permiso para copiar: el texto igual va en el enlace de WhatsApp.
        }
        this.state.busy = true;
        try {
            const url = await this.orm.call("estate.property.image", "estate_share_zip_url", [
                this.imageIds,
            ]);
            const link = document.createElement("a");
            link.href = url;
            link.download = "";
            document.body.appendChild(link);
            link.click();
            link.remove();
            this.notification.add(
                "Las fotos se descargaron en un ZIP y el mensaje está copiado. En WhatsApp, " +
                    "descomprime y arrastra las fotos al chat.",
                { type: "success", sticky: true }
            );
            this.close();
        } finally {
            this.state.busy = false;
        }
    }

    close() {
        this.actionService.doAction({ type: "ir.actions.act_window_close" });
    }
}

registry.category("actions").add("estate_whatsapp_photos", WhatsappPhotosShare);
