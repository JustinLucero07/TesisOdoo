/** @odoo-module **/

import { Component } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";

/** Aviso al guardar una cita de un cliente sin lead. */
export class VisitNoLeadDialog extends Component {
    static template = "estate_calendar.VisitNoLeadDialog";
    static components = { Dialog };
    static props = ["close", "resolve", "clientName?"];

    choose(choice) {
        this.props.resolve(choice);
        this.props.close();
    }
}

patch(FormController.prototype, {
    setup() {
        super.setup(...arguments);
        this.estateDialog = useService("dialog");
    },

    /**
     * Cita nueva con cliente y sin lead: antes de guardar se pregunta si se
     * crea el lead o se guarda sin lead (así no quedan visitas sueltas sin
     * darse cuenta).
     */
    async save(params) {
        const record = this.model.root;
        const data = record.data;
        if (
            this.props.resModel === "calendar.event" &&
            record.isNew &&
            data.appointment_type &&
            data.client_id &&
            !data.lead_id &&
            !data.estate_create_lead
        ) {
            const choice = await new Promise((resolve) => {
                this.estateDialog.add(
                    VisitNoLeadDialog,
                    { resolve, clientName: data.client_id.display_name || "" },
                    { onClose: () => resolve("cancel") }
                );
            });
            if (choice === "cancel") {
                return false;
            }
            if (choice === "create") {
                await record.update({ estate_create_lead: true });
            }
        }
        return super.save(params);
    }
});
