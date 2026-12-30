// Draw the checkout button.
import { Cart, price } from "../index";

interface Props {
  cart: Cart;
}

function label(props: Props): string {
  return price({ cents: props.cart.items.length, rounding: 0 });
}

export function Button(props: Props) {
  return <button>{label(props)}</button>;
}
