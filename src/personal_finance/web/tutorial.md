# Bienvenue : comment fonctionne le site

Deux minutes pour tout comprendre. Ce tutoriel se rouvre depuis « Mon profil ».

## 1. Le Conseiller IA

Le Conseiller IA est un assistant qui lit vos opérations et vous aide à les comprendre. Il ne modifie jamais rien tout seul : il **propose**, vous **validez ou rejetez**.

- **Classer les opérations** : il propose une catégorie pour celles qui n’en ont pas (page Opérations).
- **Repérer l’essentiel du budget** : il suggère quelles dépenses récurrentes sont incompressibles (la « survie administrative », en rouge sur les graphiques).
- **Donner des conseils** : un conseil sans question, ou une réponse à votre question libre (page Conseils), en tenant compte de votre profil et de vos objectifs.
- **Vérifier** : il donne son avis sur les mouvements inhabituels détectés (double paiement, hausse de prix, prélèvement manquant…).
- **Préparer les impôts** : il propose les déclarations à faire sur un ensemble de cases limitées comme les pensions alimentaires par enfant, les pensions reçues ou les dons caritatifs.

Chaque analyse se lance **sur un bouton**, avec une consigne libre facultative. Elle envoie une partie de vos données à OpenAI (numéros de compte, IBAN et adresses e-mail sont masqués). Le nombre de demandes est limité chaque mois. Plus votre [profil](/profile) est précis, meilleures sont les réponses.

## 2. Les pages du site

- [Comptes](/) : vos soldes, les dépenses par catégorie mois par mois, l’évolution des soldes.
- [Opérations](/transactions) : toutes les opérations, avec filtres ; vous changez une catégorie ou validez les propositions.
- [Budget](/budget) : ce qui revient régulièrement, les abonnements, la carte à débiter, le solde estimé sur 30 jours.
- [Conseils](/advice) : questions au Conseiller IA et objectifs de dépense par catégorie.
- [Impôts](/support) : récapitulatif des déclarations à prévoir.
- [Vérifications](/checks) : les mouvements récents qui méritent un coup d’œil.
- [Données](/data) : vos comptes (nom, banque, suppression), l’import des fichiers de la banque et la sauvegarde.
- [Mon profil](/profile) : ce que le Conseiller IA doit savoir de vous, votre marge de sécurité et votre épargne de fin de mois.

## 3. Importer vos données : première étape

Le site ne se connecte pas à votre banque : vous lui donnez des fichiers téléchargés dans votre espace bancaire. La première étape est le fichier **OFX**, qui contient les opérations et le solde.

1. Connectez-vous à l’espace client de votre banque, sur son site ou son application web (un ordinateur est plus simple).
2. Ouvrez la liste des opérations du compte, puis cherchez « Télécharger », « Exporter » ou « Export des opérations ».
3. Choisissez la **période la plus longue** proposée (idéalement l’année en cours et l’année précédente).
4. Choisissez le format **OFX**. Il peut s’appeler « OFX », « Money », « Quicken » ou « Microsoft Money » selon les banques ; ces formats conviennent.
5. Faites-le **pour chaque compte** (courant, épargne…). Les cartes à débit différé sont généralement dans le fichier du compte, ou à télécharger à part.
6. Sur la page [Données](/data#import), envoyez le fichier à l’étape « 1. Les opérations ». Donnez un nom à votre compte (jamais son numéro).

Réimporter un fichier ne crée pas de doublons : vous pouvez en télécharger un nouveau chaque mois. Si votre banque propose aussi un export **CSV** avec des catégories, vous pouvez l’ajouter ensuite (étape 2, facultative). Pensez à la [sauvegarde](/data#backup) de temps en temps.
