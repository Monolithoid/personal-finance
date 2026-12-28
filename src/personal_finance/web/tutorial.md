# Bienvenue : comment fonctionne le site

Deux minutes pour tout comprendre. Ce tutoriel se rouvre depuis « Réglages ».

## 1. Le Conseiller IA

Le Conseiller IA est un assistant qui lit vos opérations et vous aide à les comprendre. Il ne modifie jamais rien tout seul : il **propose**, vous **validez ou rejetez**.

- **Classer les opérations** : il propose une catégorie pour celles qui n’en ont pas (onglet Opérations).
- **Repérer l’essentiel du budget** : il suggère quelles dépenses récurrentes sont incompressibles (la « survie administrative », en rouge sur les graphiques).
- **Donner des conseils** : un bilan général, ou une réponse à votre question libre (onglet Conseils), en tenant compte de votre profil et de vos objectifs.
- **Vérifier** : il donne son avis sur les mouvements inhabituels détectés (double paiement, hausse de prix, prélèvement manquant…).
- **Préparer les impôts** : il propose les déclarations à faire sur un ensemble de cases limitées comme les pensions alimentaires par enfant, les pensions reçues ou les dons caritatifs.

Chaque analyse se lance **sur un bouton**, avec une consigne libre facultative. Elle envoie une partie de vos données à OpenAI (numéros de compte, IBAN et adresses e-mail sont masqués). Le nombre de demandes est limité chaque mois. Plus votre [profil](/settings#profile) est précis, meilleures sont les réponses.

## 2. Les onglets du site

Chaque onglet répond à une question.

- [Accueil](/) : **où j’en suis ?** Le total de vos soldes, ce que vous pouvez dépenser, ce que vous pouvez épargner, vos comptes et les dépenses du mois.
- [Opérations](/transactions) : **qu’est-ce qui s’est passé ?** Toutes les opérations, avec filtres ; vous changez une catégorie ou validez les propositions.
- [À venir](/budget) : **qu’est-ce qui m’attend ?** Le solde estimé sur 30 jours, la carte à débiter, les prélèvements et revenus réguliers, les abonnements.
- [Évolution](/history) : **est-ce que ça s’améliore ?** Les douze derniers mois, ce que coûte un mois habituel et vos soldes dans le temps.
- [Conseils](/advice) : **que faire ?** Posez une question, vérifiez si un achat est possible, fixez des objectifs.
- [Vérifications](/checks) : **y a-t-il un problème ?** Les mouvements récents à regarder ; leur nombre s’affiche sur l’onglet.
- [Impôts](/support) : **que déclarer ?** Les pensions versées et reçues, et les autres dépenses à déclarer.
- [Réglages](/settings) : l’import des fichiers de la banque, vos comptes, la marge de sécurité, l’épargne de fin de mois, votre profil et la sauvegarde.

## 3. Importer vos données : première étape

Le site ne se connecte pas à votre banque : vous lui donnez des fichiers téléchargés dans votre espace bancaire. La première étape est le fichier **OFX**, qui contient les opérations et le solde.

1. Connectez-vous à l’espace client de votre banque, sur son site ou son application web (un ordinateur est plus simple).
2. Ouvrez la liste des opérations du compte, puis cherchez « Télécharger », « Exporter » ou « Export des opérations ».
3. Choisissez la **période la plus longue** proposée (idéalement l’année en cours et l’année précédente).
4. Choisissez le format **OFX**. Il peut s’appeler « OFX », « Money », « Quicken » ou « Microsoft Money » selon les banques ; ces formats conviennent.
5. Faites-le **pour chaque compte** (courant, épargne…). Les cartes à débit différé sont généralement dans le fichier du compte, ou à télécharger à part.
6. Sur [Réglages](/settings#import), envoyez le fichier à l’étape « 1. Les opérations ». Donnez un nom à votre compte (jamais son numéro).

Réimporter un fichier ne crée pas de doublons : vous pouvez en télécharger un nouveau chaque mois. Si votre banque propose aussi un export **CSV** avec des catégories, vous pouvez l’ajouter ensuite (étape 2, facultative). Pensez à la [sauvegarde](/settings#backup) de temps en temps.
