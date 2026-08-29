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
});
