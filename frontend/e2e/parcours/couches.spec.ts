import { expect, test } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { attributsAuCentre, importer, ligne, rectangle, valeur } from './aides';
import { ouvrir, surveiller, unique } from './outils';

test('Une couche GeoJSON importée se dessine sur la carte, montre ses attributs et se télécharge', async ({ page }) => {
  const erreurs = surveiller(page);
  const couche = unique('Vergers');
  const lieu = unique('Clos');
  await ouvrir(page, 'map');

  await importer(page, rectangle(4.80, 45.70, 4.82, 45.72, { lieu, arbres: 42 }), couche);
  await expect(page.getByText(`Couche « ${couche} » importée (1 entités, CRS source 4326).`)).toBeVisible();

  // Relue depuis la base, puis dessinée : la bulle ne s'ouvre que si l'entité est réellement sous le clic.
  await page.reload();
  await expect(ligne(page, couche)).toContainText('EPSG:4326');
  await expect(ligne(page, couche)).toContainText('1 ent.');
  await page.getByRole('checkbox', { name: couche, exact: true }).check();
  const bulle = await attributsAuCentre(page, 4.81, 45.71);
  await expect(valeur(bulle, 'lieu')).toHaveText(lieu);
  await expect(valeur(bulle, 'arbres')).toHaveText('42');

  const attente = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Télécharger la couche (GeoJSON)' }).click();
  const fichier = await attente;
  const contenu = JSON.parse(await readFile(await fichier.path(), 'utf-8'));
  expect(contenu.features).toHaveLength(1);
  expect(contenu.features[0].properties).toEqual({ lieu, arbres: 42 });
  expect(contenu.features[0].geometry.coordinates[0]).toContainEqual([4.82, 45.72]);
  erreurs.verifier();
});

test('Un CSV sans coordonnées est refusé avec son explication, et une couche ne part qu’après confirmation', async ({ page }) => {
  const erreurs = surveiller(page);
  const couche = unique('Arrêts');
  await ouvrir(page, 'map');

  await importer(page, { nom: 'arrets.csv', type: 'text/csv', contenu: 'nom,quai\nMairie,A\nGare,B\n' }, couche);
  await expect(page.getByText('CSV : colonnes latitude/longitude introuvables')).toBeVisible();
  await expect(ligne(page, couche)).toHaveCount(0);

  await importer(page, { nom: 'arrets.csv', type: 'text/csv', contenu: 'nom,lat,lon\nMairie,45.76,4.83\nGare,45.75,4.85\n' }, couche);
  await expect(page.getByText(`Couche « ${couche} » importée (2 entités, CRS source 4326).`)).toBeVisible();
  await expect(page.getByText('CSV : colonnes latitude/longitude introuvables')).toHaveCount(0);

  const supprimer = page.getByRole('button', { name: `Supprimer la couche ${couche}` });
  page.once('dialog', (question) => question.dismiss());
  await supprimer.click();
  await page.reload();
  await expect(ligne(page, couche)).toHaveCount(1);

  page.once('dialog', (question) => question.accept());
  await supprimer.click();
  await expect(ligne(page, couche)).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole('heading', { name: /^Couches \(\d+\)$/ })).toBeVisible();
  await expect(ligne(page, couche)).toHaveCount(0);
  erreurs.verifier();
});

test('L’origine du Lambert-93 est convertie à ses coordonnées officielles, un EPSG inconnu est refusé', async ({ page }) => {
  const erreurs = surveiller(page);
  await ouvrir(page, 'map');
  const convertir = page.getByRole('button', { name: 'Convertir', exact: true });
  const resultat = page.locator('p.ok').filter({ hasText: '(EPSG:2154)' });

  // Définition de l'EPSG:2154 : 3° E, 46,5° N ⇒ X = 700 000 m, Y = 6 600 000 m.
  await page.getByLabel('X ou longitude').fill('3');
  await page.getByLabel('Y ou latitude').fill('46.5');
  await page.getByLabel('CRS de départ (EPSG)').fill('4326');
  await page.getByLabel("CRS d'arrivée (EPSG)").fill('2154');
  await convertir.click();
  await expect(resultat).toBeVisible();
  const [x, y] = ((await resultat.textContent()) ?? '').match(/\d[\d,]*(\.\d+)?/g)!.map((n) => Number(n.replace(/,/g, '')));
  expect(x).toBeCloseTo(700_000, 2);
  expect(y).toBeCloseTo(6_600_000, 2);

  await page.getByLabel("CRS d'arrivée (EPSG)").fill('999999');
  await convertir.click();
  await expect(page.getByText('EPSG:999999 inconnu ou invalide')).toBeVisible();
  await expect(resultat).toHaveCount(0);
  erreurs.verifier();
});
