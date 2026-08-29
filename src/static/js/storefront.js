/*
 * Alpine components for the storefront.
 *
 * The page loads the CSP build of Alpine (@alpinejs/csp), not the standard one. The
 * standard build compiles every attribute value with `new Function`, which needs
 * 'unsafe-eval' in script-src; a shop that will take card details does not open that
 * door to make a dropdown work.
 *
 * The CSP build cannot evaluate expressions, so this is the shape every component on
 * the storefront has to take, in this file and in the ones tasks 2.2 to 2.5 add:
 *
 *   - state and behaviour are declared here, in Alpine.data(), one entry per component
 *   - the template names the component and nothing else: x-data="disclosure"
 *   - a directive takes a bare property or method name, never an expression:
 *       x-show="isOpen"          not  x-show="open === true"
 *       x-on:click="toggle"      not  x-on:click="open = !open"
 *       x-bind:aria-expanded="isOpen"
 *     Modifiers still work, and their value is also a bare method name:
 *       x-on:keydown.escape.window="close"
 *   - anything a template would have computed inline becomes a getter or a method here
 *
 * A directive that carries an expression fails silently in this build: the component
 * simply does not react. Reviewing a template means reading its attribute values.
 */

document.addEventListener("alpine:init", () => {
    // Serves the header navigation and the language menu. Each x-data="disclosure" gets
    // its own call and therefore its own isOpen.
    Alpine.data("disclosure", () => ({
        isOpen: false,

        toggle() {
            this.isOpen = !this.isOpen;
        },

        close() {
            this.isOpen = false;
        },
    }));

    // The header search box. htmx:after-swap fires once the suggestions request lands,
    // so the dropdown opens with an answer already in it rather than empty first and
    // filled in a moment later. The .camel modifier is what makes this work at all:
    // htmx dispatches its events under their camelCase name, and Alpine only sees the
    // attribute after the browser has lower-cased it, so x-on's own key never matches
    // without asking Alpine to re-camel-case it before listening.
    Alpine.data("searchSuggestions", () => ({
        isOpen: false,

        open() {
            this.isOpen = true;
        },

        close() {
            this.isOpen = false;
        },
    }));

    // The product page (task 2.3). Every variant's price, SKU and stock label is
    // already on the page, translated server-side, inside the <script
    // type="application/json"> the view renders with json_script -- that tag escapes
    // for safe embedding but runs nothing, so it costs the CSP nothing either. This
    // component only ever picks between strings the server already produced; it composes
    // none of its own, which is what keeps a price or a stock label out of JavaScript's
    // hands.
    //
    // Each variant link in the template is real navigation to ?variant=<sku> first,
    // so the page works with no script at all and a crawler reads a price on every
    // variant. select() intercepts that click only once Alpine has booted.
    Alpine.data("variantPicker", () => ({
        variants: [],
        selectedSku: "",

        init() {
            const island = this.$el.querySelector("#variant-data");
            const payload = JSON.parse(island.textContent);
            this.variants = payload.variants;
            this.selectedSku = payload.selected_sku;
        },

        get selected() {
            return this.variants.find((variant) => variant.sku === this.selectedSku);
        },

        get priceLabel() {
            return this.selected.price_label;
        },

        get skuLabel() {
            return this.selected.sku;
        },

        get stockLabel() {
            return this.selected.stock_label;
        },

        get stockClass() {
            return this.selected.in_stock ? "stock-badge--available" : "stock-badge--sold-out";
        },

        // Bound to the add button's disabled attribute. The server renders the same
        // answer for the variant the page opened on, so the button is already correct
        // before Alpine runs and stays correct if it never does.
        get isSoldOut() {
            return !this.selected.in_stock;
        },

        select(event) {
            event.preventDefault();
            this.selectedSku = event.currentTarget.dataset.sku;
            window.history.pushState(null, "", event.currentTarget.getAttribute("href"));
        },
    }));
});
