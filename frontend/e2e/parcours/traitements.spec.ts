import { expect, test } from '@playwright/test';
import { attributsAuCentre, importer, ligne, rectangle, valeur } from './aides';
import { ouvrir, surveiller, unique } from './outils';

/** Aire (m²) d'un petit rectangle de longitude / latitude sur l'ellipsoïde WGS 84 : M·N·cos φ·Δλ·Δφ. */
function aire(ouest: number, sud: number, est: number, nord: number): number {
  const rad = Math.PI / 180;
  const e2 = 0.00669437999014;
  const phi = ((sud + nord) / 2) * rad;
  const w = 1 - e2 * Math.sin(phi) ** 2;
  const meridien = (6_378_137 * (1 - e2)) / w ** 1.5;
  const normale = 6_378_137 / Math.sqrt(w);
  return meridien * normale * Math.cos(phi) * (est - ouest) * rad * (nord - sud) * rad;
}

test('L’aire d’une parcelle est calculée en m² et se lit sur la carte', async ({ page }) => {
  const erreurs = surveiller(page);
  const couche = unique('Parcelle');
  const resultat = `Mesures (aire/périmètre/longueur) — ${couche}`;
  await ouvrir(page, 'map');
  await importer(page, rectangle(4.80, 45.70, 4.81, 45.71, { ref: 'AB 12' }), couche);
  await expect(page.getByText(`Couche « ${couche} » importée`)).toBeVisible();

  await page.getByRole('navigation').getByRole('link', { name: 'Traitements' }).click();
  await page.getByLabel('Traitement', { exact: true }).selectOption({ label: 'Mesures (aire/périmètre/longueur)' });
  await page.getByRole('button', { name: 'Exécuter maintenant' }).click();
  await expect(page.getByText('Sélectionnez toutes les couches d’entrée.')).toBeVisible();

  await page.getByLabel('Entrée 1').selectOption({ label: `${couche} (Polygon)` });
  await page.getByRole('button', { name: 'Exécuter maintenant' }).click();
  await expect(page.getByText(`Couche « ${resultat} » créée (1 entités).`)).toBeVisible();

  await ouvrir(page, 'map');
  await page.getByRole('checkbox', { name: resultat, exact: true }).check();
  const bulle = await attributsAuCentre(page, 4.805, 45.705);
  await expect(valeur(bulle, 'ref')).toHaveText('AB 12');
  const mesuree = Number(await valeur(bulle, 'aire_m2').textContent());
  const attendue = aire(4.80, 45.70, 4.81, 45.71); // ≈ 865 000 m²
  expect(Math.abs(mesuree / attendue - 1)).toBeLessThan(1e-4);
  erreurs.verifier();
});

test('Une recette « tampon puis union » fusionne deux arrêts voisins en une zone et se rejoue plus tard', async ({ page }) => {
  const erreurs = surveiller(page);
  const couche = unique('Arrêts L93');
  const recette = unique('Desserte');
  await ouvrir(page, 'map');
  // Deux points à 500 m l'un de l'autre, en Lambert-93 : leurs tampons de 300 m se touchent.
  await importer(page, {
    nom: 'arrets.csv', type: 'text/csv', contenu: 'nom,x,y\nMairie,700000,6600000\nGare,700500,6600000\n',
  }, couche, 2154);
  await expect(page.getByText(`Couche « ${couche} » importée (2 entités, CRS source 2154).`)).toBeVisible();

  await page.getByRole('navigation').getByRole('link', { name: 'Traitements' }).click();
  const operation = page.getByLabel('Traitement', { exact: true });
  const ajouter = page.getByRole('button', { name: /^Ajouter à la recette/ });
  await operation.selectOption({ label: 'Tampon (buffer)' });
  await page.getByLabel('Entrée 1').selectOption({ label: `${couche} (Point)` });
  await page.getByLabel('Distance (m)').fill('300');
  await ajouter.click();
  await operation.selectOption({ label: 'Union (dissoudre)' });
  await page.getByLabel('Entrée 1').selectOption({ label: '↳ Étape 1 : Tampon (buffer)' });
  await ajouter.click();
  await page.getByLabel('Nom de la recette').fill(recette);
  await page.getByRole('button', { name: 'Enregistrer & exécuter' }).click();
  await expect(page.getByText(`Recette exécutée → « ${recette} — étape 2 » (1 entités).`)).toBeVisible();

  await page.reload();
  const fiche = page.locator('.recipes li').filter({ hasText: recette });
  await expect(fiche).toContainText('2 étape(s)');
  await fiche.getByRole('button', { name: 'Rejouer' }).click();
  await expect(page.getByText(`« ${recette} » rejouée → « ${recette} — étape 2 » (1 entités).`)).toBeVisible();

  // Un seul polygone, et non un multipolygone : les 300 m et la projection d'origine ont été respectés.
  await page.getByRole('navigation').getByRole('link', { name: 'Carte' }).click();
  const zones = ligne(page, `${recette} — étape 2`);
  await expect(zones).toHaveCount(2);
  await expect(zones.first().getByText('POLYGON', { exact: true })).toBeVisible();
  await expect(ligne(page, `${recette} — étape 1`).first()).toContainText('2 ent.');
  erreurs.verifier();
});
