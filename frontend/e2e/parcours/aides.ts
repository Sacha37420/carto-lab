/** Gestes communs aux parcours de carto-lab : importer un fichier et retrouver sa ligne dans le catalogue. */
import { expect, type Locator, type Page } from '@playwright/test';

export interface Fichier { nom: string; type: string; contenu: string }

/** Rectangle en longitude / latitude, avec ses attributs, prêt à importer. */
export function rectangle(ouest: number, sud: number, est: number, nord: number, attributs: object): Fichier {
  return {
    nom: 'parcelles.geojson',
    type: 'application/geo+json',
    contenu: JSON.stringify({
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        properties: attributs,
        geometry: { type: 'Polygon', coordinates: [[[ouest, sud], [est, sud], [est, nord], [ouest, nord], [ouest, sud]]] },
      }],
    }),
  };
}

/** Remplit le bloc « Importer une couche » et l'envoie, sans juger du résultat. */
export async function importer(page: Page, fichier: Fichier, couche: string, epsg?: number): Promise<void> {
  await page.getByLabel('Fichier de la couche').setInputFiles({
    name: fichier.nom, mimeType: fichier.type, buffer: Buffer.from(fichier.contenu, 'utf-8'),
  });
  await page.getByLabel('Nom de la couche').fill(couche);
  if (epsg) await page.getByLabel('CRS source (EPSG), si absent du fichier').fill(String(epsg));
  await page.getByRole('button', { name: 'Importer', exact: true }).click();
}

/** Ligne d'une couche dans le catalogue (nom exact : une couche calculée reprend le nom de sa source). */
export function ligne(page: Page, couche: string): Locator {
  return page.locator('.layer-list li').filter({ has: page.getByText(couche, { exact: true }) });
}

/** Longitude / latitude → mètres Web Mercator (EPSG:3857), le repère des coordonnées affichées sous la carte. */
function mercator(lon: number, lat: number): [number, number] {
  const rad = Math.PI / 180;
  return [6_378_137 * lon * rad, 6_378_137 * Math.log(Math.tan(Math.PI / 4 + (lat * rad) / 2))];
}

/**
 * Attend que la carte soit cadrée sur le point donné (centre de la couche qu'on vient d'activer), clique dessus
 * et rend la bulle d'attributs. Un clic pendant le cadrage animé l'arrêterait net (OpenLayers, `DragPan`) et la
 * couche resterait hors du centre : on suit donc d'abord les coordonnées affichées sous le curseur, sans cliquer.
 */
export async function attributsAuCentre(page: Page, lon: number, lat: number): Promise<Locator> {
  const [x, y] = mercator(lon, lat);
  const carte = page.locator('.map');
  const boite = (await carte.boundingBox())!;
  const curseur = page.getByText(/^\s*Curseur :/);
  let pas = 0;
  await expect.poll(async () => {
    // Un pixel d'écart à chaque lecture : les coordonnées ne sont relues que si la souris bouge.
    pas = 1 - pas;
    await page.mouse.move(boite.x + boite.width / 2 + pas, boite.y + boite.height / 2);
    const lu = /(-?[\d.]+), (-?[\d.]+)/.exec((await curseur.textContent()) ?? '');
    return lu ? Math.round(Math.hypot(Number(lu[1]) - x, Number(lu[2]) - y)) : Infinity;
  }, { message: 'écart (m) entre le centre de la carte et celui de la couche', timeout: 10_000 }).toBeLessThan(60);
  await carte.click();
  const bulle = page.locator('.ol-popup');
  await expect(bulle).toBeVisible();
  return bulle;
}

export function valeur(bulle: Locator, attribut: string): Locator {
  return bulle.locator('tr').filter({ has: bulle.page().getByText(attribut, { exact: true }) }).locator('td');
}
