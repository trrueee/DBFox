declare module "virtual:dbfox-product-frontends" {
  const productFrontends: ReadonlyMap<string, () => Promise<import("./features/dlc/types").DlcModule>>;
  export default productFrontends;
}
